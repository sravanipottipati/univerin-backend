"""Offers paid by UNIVERIN."""
import uuid
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AuditLog
from adminpanel.test_dashboard import API, signed_in
from billing.models import OrderPricingBreakdown
from orders.models import Order
from users.models import User
from vendors.models import Product, Vendor

from .models import RestaurantCoupon, UniverinOffer, UniverinOfferUse

BUYER = (17.412, 78.4867)


@override_settings(BILLING_V2_ENABLED=True, DEBUG=False)
class UniverinOfferTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000501', user_type='buyer')
        self.shop = self.make_shop('9000000502', 'Our Shop', 'Rajampet')
        self.other = self.make_shop('9000000503', 'Other Shop', 'Kodur')
        self.meal = self.dish(self.shop, 'Meal', '300.00', 'Meals')
        self.cake = self.dish(self.shop, 'Cake', '100.00', 'Desserts')
        self.other_meal = self.dish(self.other, 'Dosa', '300.00', 'Tiffins')
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def make_shop(self, phone, name, town):
        owner = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=owner, shop_name=name, category='restaurant', phone_number='9', address='x', town=town,
                                     status='approved', bank_account_number='1234567890', bank_ifsc_code='TEST0001234',
                                     latitude=17.3850, longitude=78.4867)

    def dish(self, shop, name, price, category):
        return Product.objects.create(vendor=shop, name=name, price=D(price), gst_percentage=D('5'), category=category,
                                      gst_pricing_mode='exclusive')

    def offer(self, code='UNI50', **kw):
        now = timezone.now()
        f = dict(name='Offer', code=code, discount_type='flat', discount_value=D('50'), budget=D('1000'),
                 starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5))
        return UniverinOffer.objects.create(**{**f, **kw})

    def quote(self, code='auto', products=None, shop=None, buyer_client=None):
        r = (buyer_client or self.client).post('/api/billing/quote/', {
            'vendor_id': str((shop or self.shop).pk), 'delivery_latitude': BUYER[0], 'delivery_longitude': BUYER[1],
            'items': [{'product_id': str(p.pk), 'quantity': 1} for p in products or [self.meal]], 'coupon_code': code}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def order(self, code):
        with patch('orders.views.create_notification'):
            return self.client.post('/api/orders/place/', {
                'vendor_id': str(self.shop.pk), 'client_request_id': str(uuid.uuid4()), 'delivery_address': 'A',
                'delivery_latitude': BUYER[0], 'delivery_longitude': BUYER[1], 'payment_mode': 'cod',
                'items': [{'product_id': str(self.meal.pk), 'quantity': 1}], 'coupon_code': code}, format='json')

    def test_only_the_buyer_total_and_univerin_income_change(self):
        self.offer()
        for model in ('A', 'B'):
            Vendor.objects.filter(pk=self.shop.pk).update(pricing_model=model)
            off, on = self.quote('')['breakdown'], self.quote('UNI50')['breakdown']
            self.assertEqual(off['pricing_model'], model)
            changed = {k for k in off if off[k] != on[k]}
            self.assertEqual(changed, {'univerin_discount', 'customer_total', 'univerin_revenue', 'coupon'})
            self.assertEqual(D(off['customer_total']) - D(on['customer_total']), D('50'))
            self.assertEqual(D(off['univerin_revenue']) - D(on['univerin_revenue']), D('50'))

    def test_bigger_one_is_chosen_and_never_both(self):
        self.offer()
        now = timezone.now()
        mine = RestaurantCoupon.objects.create(vendor=self.shop, name='Shop', code='SHOP40', discount_type='flat', discount_value=D('40'),
                                               channel='online', starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
                                               status='active')
        q = self.quote()
        self.assertEqual((q['coupon']['code'], q['coupon']['paid_by']), ('UNI50', 'univerin'))
        self.assertEqual(D(q['breakdown']['restaurant_discount']), D('0'))
        self.assertEqual({c['code']: c['paid_by'] for c in q['available_coupons']}, {'SHOP40': 'restaurant', 'UNI50': 'univerin'})
        self.assertEqual(D(self.quote('SHOP40')['breakdown']['univerin_discount']), D('0'))
        mine.discount_value = D('50')
        mine.save()
        self.assertEqual(self.quote()['coupon']['code'], 'SHOP40')   # tie: the restaurant's

    def test_targets(self):
        town = self.offer('TOWN', target='towns', towns=['rajampet '])
        shops = self.offer('SHOPS', target='restaurants')
        shops.vendors.add(self.other)
        self.offer('SWEET', target='categories', categories=['desserts'], discount_type='percent', discount_value=D('20'), max_discount=D('60'))
        dish = self.offer('DISH', target='products', discount_value=D('500'))
        dish.products.add(self.cake)
        both = [self.meal, self.cake]
        self.assertEqual(D(self.quote('TOWN')['coupon']['discount']), D('50'))
        self.assertIn('not valid at this restaurant', self.quote('TOWN', [self.other_meal], self.other)['coupon_error'])
        self.assertIn('not valid at this restaurant', self.quote('SHOPS')['coupon_error'])
        self.assertIsNone(self.quote('SHOPS', [self.other_meal], self.other)['coupon_error'])
        self.assertEqual(D(self.quote('SWEET', both)['coupon']['discount']), D('20'))      # 20% of the cake only
        self.assertIn('items in your cart', self.quote('SWEET')['coupon_error'])
        self.assertEqual(D(self.quote('DISH', both)['coupon']['discount']), D('100'))      # never more than the item
        self.assertEqual([c['code'] for c in self.quote('', [self.meal])['available_coupons']], [town.code])
        offers = self.client.get(f'/api/offers/shop/{self.shop.pk}/').data['univerin_offers']
        self.assertEqual({o['code'] for o in offers}, {'TOWN', 'SWEET', 'DISH'})

    def test_minimum_maximum_dates_and_pause(self):
        o = self.offer(discount_type='percent', discount_value=D('50'), max_discount=D('80'), min_order=D('350'))
        self.assertIn('at least', self.quote('UNI50')['coupon_error'])
        self.assertIsNone(self.quote()['coupon'])
        self.assertEqual(D(self.quote('UNI50', [self.meal, self.cake])['coupon']['discount']), D('80'))
        for change in ({'status': 'paused'}, {'status': 'active', 'ends_at': timezone.now() - timedelta(minutes=1)},
                       {'ends_at': timezone.now() + timedelta(days=9), 'starts_at': timezone.now() + timedelta(days=2)}):
            UniverinOffer.objects.filter(pk=o.pk).update(**change)
            self.assertIsNone(self.quote('UNI50', [self.meal, self.cake])['coupon'])

    def test_first_order_only(self):
        self.offer(first_order_only=True)
        self.assertEqual(D(self.quote('UNI50')['coupon']['discount']), D('50'))
        o = Order.objects.create(buyer=self.buyer, vendor=self.other, total_amount=100, delivery_address='x', status='cancelled')
        self.assertEqual(D(self.quote('UNI50')['coupon']['discount']), D('50'))     # a cancelled order does not count
        Order.objects.filter(pk=o.pk).update(status='delivered')
        self.assertIn('first UNIVERIN order', self.quote('UNI50')['coupon_error'])
        self.assertIsNone(self.quote()['coupon'])                                   # not picked by itself either

    def test_order_saves_the_use_and_cancel_gives_it_back(self):
        o = self.offer(budget=D('60'))
        res = self.order('UNI50')
        self.assertEqual(res.status_code, 201, res.data)
        use, b = UniverinOfferUse.objects.get(), OrderPricingBreakdown.objects.get()
        self.assertEqual((use.offer_id, use.discount, b.univerin_discount, b.restaurant_discount), (o.id, D('50.00'), D('50.00'), D('0.00')))
        self.assertEqual(Order.objects.get().total_amount, b.customer_total)
        # One use per buyer, and only ₹10 of the budget is left for anyone else.
        self.assertIsNotNone(self.quote('UNI50')['coupon_error'])
        friend = APIClient()
        friend.force_authenticate(User.objects.create(full_name='F', phone_number='9000000509', user_type='buyer'))
        self.assertIn('fully used up', self.quote('UNI50', buyer_client=friend)['coupon_error'])
        self.assertIsNone(self.quote(buyer_client=friend)['coupon'])
        order = Order.objects.get()
        order.status = 'cancelled'
        order.save(update_fields=['status'])
        self.assertIsNone(self.quote('UNI50')['coupon_error'])
        self.assertIsNone(self.quote('UNI50', buyer_client=friend)['coupon_error'])

    def test_per_buyer_limit(self):
        self.offer()
        self.order('UNI50')
        self.assertIn('already used', self.quote('UNI50')['coupon_error'])
        self.assertEqual(self.order('UNI50').status_code, 400)

    @override_settings(BILLING_V2_ENABLED=False)
    def test_hidden_with_the_current_billing(self):
        self.offer()
        self.assertEqual(self.client.get(f'/api/offers/shop/{self.shop.pk}/').data['univerin_offers'], [])

    # ── admin website ──
    def form(self, **kw):
        return {**{'name': 'Launch offer', 'code': 'launch50', 'discount_type': 'flat', 'discount_value': '50', 'min_order': '400',
                   'budget': '5000', 'per_buyer_limit': 1, 'lifetime': True, 'target': 'all'}, **kw}

    def test_admin_creates_changes_and_ends(self):
        boss = signed_in('super_admin', scope_all=True, email='boss@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        url = API + 'univerin-offers/'

        def post(path='', **kw):
            return boss.post(url + path, self.form(**kw), format='json', **h)
        for bad in ({'budget': '20'}, {'budget': ''}, {'discount_type': 'percent', 'max_discount': ''}, {'target': 'towns', 'towns': []},
                    {'lifetime': False}, {'lifetime': False, 'ends_on': '2020-01-01'}, {'code': 'a'}, {'discount_value': '0'},
                    {'target': 'products', 'product_ids': ['x']}, {'target': 'restaurants', 'vendor_ids': [str(uuid.uuid4())]}):
            self.assertEqual(post(**bad).status_code, 400, bad)
        r = post()
        self.assertEqual(r.status_code, 201, r.data)
        o = r.data['offer']
        self.assertEqual((o['code'], o['state'], o['lifetime'], o['loss_note']), ('LAUNCH50', 'live', True, ''))
        self.assertEqual(post().status_code, 400)                                       # code already used
        self.assertIn('loses', post('preview/', min_order='100').data['loss_note'])
        self.assertIn('Rajampet', boss.get(url + 'options/').data['towns'])
        self.assertEqual(boss.get(url + 'products/?q=cak').data['products'][0]['name'], 'Cake')
        r = boss.patch(f"{url}{o['id']}/", self.form(target='products', product_ids=[str(self.cake.pk)]), format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['offer']['products'][0]['name'], 'Cake')
        for action, status in (('pause', 'paused'), ('resume', 'active'), ('end', 'ended')):
            self.assertEqual(boss.post(f"{url}{o['id']}/{action}/", {}, format='json', **h).data['offer']['status'], status)
        self.assertEqual(boss.post(f"{url}{o['id']}/resume/", {}, format='json', **h).status_code, 400)
        self.assertEqual(len(boss.get(url).data['offers']), 1)
        self.assertEqual(AuditLog.objects.filter(entity='univerin_offer').count(), 5)

    def admin(self, role, email, **kw):
        c = signed_in(role, email=email, **kw)
        c.credentials(HTTP_X_ADMIN_CSRF=c.get(API + 'auth/me/').data['csrf'])
        return c

    def test_town_admin_asks_and_super_admin_approves(self):
        url = API + 'univerin-offers/'
        boss, town = self.admin('super_admin', 'boss@univerin.in', scope_all=True), self.admin('town_admin', 't@univerin.in', towns=['Rajampet'])
        far = self.admin('town_admin', 'k@univerin.in', towns=['Kodur'])
        ask = lambda c=town, **kw: c.post(url, self.form(**kw), format='json')
        act = lambda c, o, action, **kw: c.post(f"{url}{o['id']}/{action}/", {'version': o['version'], **kw}, format='json')
        for bad in ({}, {'target': 'categories', 'categories': ['Meals']}, {'target': 'towns', 'towns': ['Rajampet', 'Kodur']},
                    {'target': 'restaurants', 'vendor_ids': [str(self.other.pk)]}, {'target': 'products', 'product_ids': [str(self.other_meal.pk)]}):
            self.assertEqual(ask(**bad).status_code, 400, bad)
        mine = {'target': 'towns', 'towns': ['Rajampet'], 'min_order': '100'}
        r = ask(**mine)
        self.assertEqual((r.status_code, r.data['offer']['state']), (201, 'pending'), r.data)
        o = r.data['offer']
        self.assertIsNone(self.quote()['coupon'])
        self.assertIsNotNone(self.quote('LAUNCH50')['coupon_error'])
        for c, action in ((town, 'approve'), (town, 'reject'), (far, 'end'), (far, 'pause')):
            self.assertEqual(act(c, o, action).status_code, 403, action)
        self.assertEqual(act(boss, o, 'resume').status_code, 400)            # only approve starts it
        # Changed after the Super Admin opened it: he must look again.
        o2 = town.patch(f"{url}{o['id']}/", self.form(**mine, discount_value='40'), format='json').data['offer']
        self.assertEqual(act(boss, o, 'approve').status_code, 409)
        self.assertEqual(act(boss, o2, 'approve').data['offer']['state'], 'live')
        self.assertEqual(D(self.quote()['coupon']['discount']), D('40'))
        # Any change, or starting again after a pause, waits again.
        o3 = town.patch(f"{url}{o['id']}/", self.form(**mine, discount_value='300'), format='json').data['offer']
        self.assertEqual(o3['state'], 'pending')
        self.assertIsNone(self.quote()['coupon'])
        self.assertEqual(act(boss, o3, 'reject').status_code, 400)
        self.assertEqual(act(boss, o3, 'reject', reason='Too much').data['offer']['decision_note'], 'Too much')
        o4 = town.patch(f"{url}{o['id']}/", self.form(**mine), format='json').data['offer']
        act(boss, o4, 'approve')
        self.assertEqual(act(town, o4, 'pause').data['offer']['status'], 'paused')
        self.assertEqual(act(town, o4, 'resume').data['offer']['status'], 'pending')
        # The Super Admin's own offer is not theirs to change.
        own = boss.post(url, self.form(**mine, code='BOSS50'), format='json').data['offer']
        self.assertEqual(own['state'], 'live')
        self.assertEqual(act(town, own, 'pause').status_code, 403)
        rows = {x['code']: x['can_change'] for x in town.get(url).data['offers']}
        self.assertEqual(rows, {'LAUNCH50': True, 'BOSS50': False})
        self.assertEqual(town.get(url + 'options/').data['towns'], ['Rajampet'])

    def test_model_a_only(self):
        self.offer(target='towns', towns=['Rajampet'], model_a_only=True)
        self.assertIsNone(self.quote()['coupon'])
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='A')
        self.assertEqual(self.quote()['coupon']['code'], 'UNI50')

    def test_other_staff_can_only_ask(self):
        staff = signed_in('marketing_admin', scope_all=True, email='m@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': staff.get(API + 'auth/me/').data['csrf']}
        self.assertFalse(staff.get(API + 'univerin-offers/').data['can_manage'])
        self.assertEqual(staff.post(API + 'univerin-offers/', self.form(), format='json', **h).data['offer']['state'], 'pending')
