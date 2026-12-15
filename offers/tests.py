from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AuditLog
from adminpanel.test_dashboard import API, signed_in
from users.models import User
from vendors.models import Vendor

from .models import CouponClaim, CouponRedemption, RestaurantCoupon


def shop(phone, name='Rashi Cafe', town='Rajampet'):
    owner = User.objects.create(full_name=f'Owner {name}', phone_number=phone, user_type='vendor')
    return owner, Vendor.objects.create(user=owner, shop_name=name, category='cafe', phone_number='9', address='x',
                                        town=town, status='approved', is_visible=True)


def client(user):
    c = APIClient(); c.force_authenticate(user); return c


FORM = {'name': 'Weekend 20% off', 'code': 'rashi20', 'discount_type': 'percent', 'discount_value': '20',
        'max_discount': '100', 'min_bill': '300', 'per_customer_limit': 1, 'total_quantity': 2}


@override_settings(DEBUG=False)
class CouponFlowTests(TestCase):
    def setUp(self):
        self.owner, self.shop = shop('9910000001')
        self.other_owner, self.other = shop('9910000002', 'Kodur Meals', 'Kodur')
        self.buyer = User.objects.create(full_name='Aaliyah', phone_number='9910000003', user_type='buyer')
        self.seller = client(self.owner)
        form = dict(FORM, ends_at=(timezone.localdate() + timedelta(days=10)).isoformat())
        r = self.seller.post('/api/offers/seller/coupons/', form, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.cid = r.data['coupon']['id']
        self.assertEqual(r.data['coupon']['status'], 'active')   # founder: no approval needed
        self.assertEqual(r.data['coupon']['code'], 'RASHI20')

    def approve(self):
        boss = signed_in('super_admin', scope_all=True, email='boss@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        return boss, h

    def test_lifetime_offer(self):
        r = self.seller.patch(f'/api/offers/seller/coupons/{self.cid}/', {'lifetime': True}, format='json')
        self.assertEqual((r.status_code, r.data['coupon']['lifetime']), (200, True), r.data)
        # Editing something else keeps it lifetime; picking a date ends it.
        r = self.seller.patch(f'/api/offers/seller/coupons/{self.cid}/', {'terms': 'x'}, format='json')
        self.assertTrue(r.data['coupon']['lifetime'])
        day = (timezone.localdate() + timedelta(days=5)).isoformat()
        r = self.seller.patch(f'/api/offers/seller/coupons/{self.cid}/', {'lifetime': False, 'ends_at': day}, format='json')
        self.assertFalse(r.data['coupon']['lifetime'])

    def test_full_dine_in_flow(self):
        b = client(self.buyer)
        self.approve()
        offers = b.get(f'/api/offers/shop/{self.shop.id}/').data['offers']
        self.assertEqual(offers[0]['headline'], '20% off up to ₹100 on bills above ₹300')
        cl = b.post(f'/api/offers/coupons/{self.cid}/claim/', format='json').data['claim']
        self.assertTrue(cl['qr'].startswith('UNIVERIN:CPN:') and len(cl['qr']) > 40)
        self.assertEqual(b.post(f'/api/offers/coupons/{self.cid}/claim/', format='json').data['claim']['id'], cl['id'])  # same claim
        # Below minimum bill
        self.assertFalse(self.seller.post('/api/offers/seller/verify/', {'code': cl['qr'], 'bill_amount': '250'}, format='json').data['ok'])
        v = self.seller.post('/api/offers/seller/verify/', {'code': cl['code'], 'bill_amount': '1000'}, format='json').data
        self.assertEqual((v['discount'], v['to_pay']), ('100.00', '900.00'))   # capped at max discount
        r1 = self.seller.post('/api/offers/seller/redeem/', {'code': cl['qr'], 'bill_amount': '400', 'request_id': 'r-1'}, format='json')
        self.assertEqual(r1.data['redemption']['discount'], '80.00')
        again = self.seller.post('/api/offers/seller/redeem/', {'code': cl['qr'], 'bill_amount': '400', 'request_id': 'r-1'}, format='json')
        self.assertTrue(again.data['repeat'])                                    # same tap twice → one redemption
        dup = self.seller.post('/api/offers/seller/redeem/', {'code': cl['qr'], 'bill_amount': '400', 'request_id': 'r-2'}, format='json')
        self.assertEqual(dup.data['error'], 'This coupon was already used.')
        self.assertEqual(CouponRedemption.objects.count(), 1)
        r = CouponRedemption.objects.get()
        self.assertEqual((r.restaurant_funded, r.univerin_funded), (Decimal('80.00'), Decimal('0.00')))
        self.assertEqual(b.get('/api/offers/mine/').data['coupons'][0]['state'], 'used')

    def test_isolation_expiry_and_limits(self):
        self.approve()
        cl = client(self.buyer).post(f'/api/offers/coupons/{self.cid}/claim/', format='json').data['claim']
        other = client(self.other_owner).post('/api/offers/seller/redeem/', {'code': cl['code'], 'bill_amount': '500', 'request_id': 'x1'}, format='json')
        self.assertEqual(other.data['error'], 'This coupon belongs to another restaurant.')
        RestaurantCoupon.objects.filter(id=self.cid).update(ends_at=timezone.now() - timedelta(minutes=1))
        r = self.seller.post('/api/offers/seller/redeem/', {'code': cl['code'], 'bill_amount': '500', 'request_id': 'x2'}, format='json')
        self.assertEqual(r.data['error'], 'This offer has expired.')
        self.assertEqual(client(self.buyer).get('/api/offers/mine/').data['coupons'][0]['state'], 'expired')

    def test_quantity_limit_and_reversal_with_audit(self):
        boss, h = self.approve()
        buyers = [User.objects.create(full_name=f'B{i}', phone_number=f'99100001{i}0', user_type='buyer') for i in range(3)]
        claims = [client(u).post(f'/api/offers/coupons/{self.cid}/claim/', format='json').data for u in buyers]
        for i in range(2):
            self.seller.post('/api/offers/seller/redeem/', {'code': claims[i]['claim']['code'], 'bill_amount': '500', 'request_id': f'q{i}'}, format='json')
        third = self.seller.post('/api/offers/seller/redeem/', {'code': claims[2]['claim']['code'], 'bill_amount': '500', 'request_id': 'q2'}, format='json')
        self.assertEqual(third.data['error'], 'This offer is fully used up.')
        rid = CouponRedemption.objects.first().id
        self.assertEqual(boss.post(API + f'coupon-redemptions/{rid}/reverse/', {'reason': 'x'}, format='json', **h).status_code, 400)
        self.assertEqual(boss.post(API + f'coupon-redemptions/{rid}/reverse/', {'reason': 'Bill was cancelled'}, format='json', **h).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='coupon_redemption_reversed').exists())
        # The freed quantity can be used again.
        ok = self.seller.post('/api/offers/seller/redeem/', {'code': claims[2]['claim']['code'], 'bill_amount': '500', 'request_id': 'q3'}, format='json')
        self.assertTrue(ok.data['ok'], ok.data)

    def test_shared_funding_and_rules(self):
        boss, h = self.approve()
        r = boss.post(API + f'coupons/{self.cid}/funding/', {'funding': 'shared', 'univerin_share_pct': '40'}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        cl = client(self.buyer).post(f'/api/offers/coupons/{self.cid}/claim/', format='json').data['claim']
        self.seller.post('/api/offers/seller/redeem/', {'code': cl['code'], 'bill_amount': '500', 'request_id': 's1'}, format='json')
        red = CouponRedemption.objects.get()
        self.assertEqual((red.discount_amount, red.restaurant_funded, red.univerin_funded), (Decimal('100.00'), Decimal('60.00'), Decimal('40.00')))
        bad = self.seller.post('/api/offers/seller/coupons/', dict(FORM, code='BIG90', discount_value='90',
                               ends_at=(timezone.localdate() + timedelta(days=3)).isoformat()), format='json')
        self.assertIn('at most 50%', bad.data['error'])
        dup = self.seller.post('/api/offers/seller/coupons/', dict(FORM, ends_at=(timezone.localdate() + timedelta(days=3)).isoformat()), format='json')
        self.assertIn('already used', dup.data['error'])
        self.assertEqual(client(self.buyer).get('/api/offers/seller/coupons/').status_code, 403)   # buyers cannot manage

    def test_first_time_only(self):
        self.approve()
        RestaurantCoupon.objects.filter(id=self.cid).update(first_time_only=True)
        from orders.models import Order
        Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('100'), delivery_address='x',
                             payment_mode='cod', status='delivered')
        r = client(self.buyer).post(f'/api/offers/coupons/{self.cid}/claim/', format='json')
        self.assertIn('first-time', r.data['error'])


@override_settings(DEBUG=False)
class ApprovalSettingTests(TestCase):
    def test_when_switched_on_new_coupons_wait_and_suspend_works(self):
        owner, s = shop('9910000101')
        boss = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        r = boss.put(API + 'settings/coupons/', {'approval_required': True, 'max_percent': '50', 'max_flat': '500'}, format='json', **h)
        self.assertTrue(r.data['approval_required'])
        c = client(owner).post('/api/offers/seller/coupons/', dict(FORM, ends_at=(timezone.localdate() + timedelta(days=5)).isoformat()), format='json').data['coupon']
        self.assertEqual(c['status'], 'pending')
        self.assertEqual(boss.post(API + f"coupons/{c['id']}/approve/", format='json', **h).status_code, 200)
        self.assertEqual(boss.post(API + f"coupons/{c['id']}/suspend/", {'reason': 'Fake offer'}, format='json', **h).data['coupon']['status'], 'suspended')


class GuessLimitTests(TestCase):
    def test_wrong_codes_are_limited(self):
        from django.core.cache import cache
        cache.clear()
        owner, s = shop('9910000201')
        c = client(owner)
        for i in range(20):
            self.assertEqual(c.post('/api/offers/seller/verify/', {'code': f'WRONG{i:03d}', 'bill_amount': '100'}, format='json').status_code, 400)
        self.assertEqual(c.post('/api/offers/seller/verify/', {'code': 'ANY', 'bill_amount': '100'}, format='json').status_code, 429)
        self.assertEqual(c.post('/api/offers/seller/redeem/', {'code': 'ANY', 'bill_amount': '100', 'request_id': 'z'}, format='json').status_code, 429)
