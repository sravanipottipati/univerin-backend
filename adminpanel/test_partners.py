from decimal import Decimal

from django.test import TestCase, override_settings

from delivery_partner.models import DeliveryPartner
from orders.models import DeliveryOffer, Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class PartnerTests(TestCase):
    def setUp(self):
        self.n = 0
        self.buyer = self.user('buyer')
        self.shop = Vendor.objects.create(user=self.user('vendor'), shop_name='Nellore Biryani', category='restaurant',
                                          phone_number='9400099999', address='x', town='Nellore')
        self.waiting = self.partner('Ramu', 'Nellore', status='pending_verification', aadhaar='123412341234')
        self.free = self.partner('Somu', 'Nellore', online=True)
        self.busy = self.partner('Gopi', 'Nellore', online=True)
        self.kavali = self.partner('Kavali DP', 'Kavali', online=True)
        self.order = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('300'),
                                          status='preparing', delivery_address='x', payment_mode='cod')
        Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('200'), status='dispatched',
                             delivery_address='x', payment_mode='cod', delivery_partner=self.busy.user, dp_status='picked_up')

    def user(self, kind, name='U', town=None):
        self.n += 1
        return User.objects.create(full_name=name, phone_number=f'94000{self.n:05d}', user_type=kind, town=town)

    def partner(self, name, town, status='approved', online=False, aadhaar=''):
        return DeliveryPartner.objects.create(user=self.user('delivery_partner', name, town), status=status,
                                              is_online=online, aadhaar_number=aadhaar)

    def post(self, c, url, **body):
        body.setdefault('reason', 'Checked documents on call')
        return c.post(API + url, body, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    def test_list_scoped_and_masked(self):
        c = signed_in('town_admin', towns=['Nellore'])
        d = c.get(API + 'partners/').data
        self.assertEqual(d['total'], 3)
        self.assertEqual(d['counts']['waiting'], 1)
        self.assertEqual(d['partners'][0]['name'], 'Ramu')  # waiting first
        detail = c.get(API + f'partners/{self.waiting.id}/').data
        self.assertEqual(detail['documents']['aadhaar_number'], '••••••••1234')
        self.assertEqual(c.get(API + f'partners/{self.kavali.id}/').status_code, 404)

    def test_approve_and_reject(self):
        c = signed_in('delivery_ops', scope_all=True)
        r = self.post(c, f'partners/{self.waiting.id}/approve/')                 # 31 Dec 2026: documents are mandatory
        self.assertEqual(r.status_code, 400)
        self.assertIn('Selfie', r.data['missing'])
        self.assertIn('Selfie', c.get(API + f'partners/{self.waiting.id}/').data['missing'])
        DeliveryPartner.objects.filter(pk=self.waiting.pk).update(
            aadhaar_document='a/1', driving_licence_document='d/1', selfie_photo='s/1', vehicle_type='bike',
            vehicle_number='AP04AB1234', payout_method='upi', upi_id='ramu@upi')
        self.assertEqual(self.post(c, f'partners/{self.waiting.id}/approve/').status_code, 200)
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.status, 'approved')
        r = self.post(c, f'partners/{self.busy.id}/reject/')
        self.assertEqual(r.status_code, 400)  # on a delivery
        self.assertTrue(AuditLog.objects.filter(action='partner_approve').exists())

    def test_hold_and_release(self):
        # Founder, 31 Dec 2026: an approved partner can be put on hold and back.
        c = signed_in('delivery_ops', scope_all=True)
        self.assertEqual(self.post(c, f'partners/{self.busy.id}/hold/').status_code, 400)       # on a delivery
        self.assertEqual(self.post(c, f'partners/{self.waiting.id}/hold/').status_code, 400)    # not approved yet
        self.assertEqual(self.post(c, f'partners/{self.free.id}/hold/', reason='Late deliveries this week').status_code, 200)
        self.free.refresh_from_db()
        self.assertEqual((self.free.status, self.free.is_online), ('on_hold', False))
        self.assertEqual(c.get(API + f'partners/{self.free.id}/').data['state'], 'on_hold')
        from rest_framework.test import APIClient
        rider = APIClient(); rider.force_authenticate(self.free.user)
        r = rider.post('/api/dp/duty/toggle/', {}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('on hold: Late deliveries this week', r.data['error'])
        self.assertEqual(self.post(c, f'partners/{self.free.id}/release/').status_code, 200)
        self.free.refresh_from_db()
        self.assertEqual(self.free.status, 'approved')
        self.assertTrue(AuditLog.objects.filter(action='partner_hold').exists())

    def test_support_cannot_change_partner(self):
        c = signed_in('support', scope_all=True)
        self.assertEqual(self.post(c, f'partners/{self.waiting.id}/approve/').status_code, 403)

    def test_assignable_excludes_busy_and_other_towns(self):
        c = signed_in('super_admin', scope_all=True)
        names = [p['name'] for p in c.get(API + f'orders/{self.order.id}/partners/').data['partners']]
        self.assertEqual(names, ['Somu'])

    def test_assign_cancels_offers_and_take_back(self):
        DeliveryOffer.objects.create(order=self.order, delivery_partner=self.kavali.user, status='pending',
                                     expires_at=self.order.created_at)
        c = signed_in('super_admin', scope_all=True)
        r = self.post(c, f'orders/{self.order.id}/partner/assign/', partner_id=str(self.busy.id))
        self.assertEqual(r.status_code, 400)  # already busy
        r = self.post(c, f'orders/{self.order.id}/partner/assign/', partner_id=str(self.free.id))
        self.assertEqual(r.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_partner_id, self.free.user_id)
        self.assertEqual(self.order.dp_status, 'accepted')
        self.assertFalse(DeliveryOffer.objects.filter(order=self.order, status='pending').exists())
        self.assertEqual(self.post(c, f'orders/{self.order.id}/partner/assign/', partner_id=str(self.free.id)).status_code, 400)
        r = self.post(c, f'orders/{self.order.id}/partner/take-back/')
        self.assertEqual(r.status_code, 200)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivery_partner_id)
        self.assertEqual(self.order.dp_status, 'unassigned')
        self.assertTrue(AuditLog.objects.filter(action='order_partner_taken_back').exists())

    def test_cannot_take_back_after_pickup(self):
        picked = Order.objects.get(dp_status='picked_up')
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.post(c, f'orders/{picked.id}/partner/take-back/').status_code, 400)

    def test_town_admin_cannot_assign_other_town_partner(self):
        c = signed_in('town_admin', towns=['Nellore'])
        r = self.post(c, f'orders/{self.order.id}/partner/assign/', partner_id=str(self.kavali.id))
        self.assertEqual(r.status_code, 403)


@override_settings(DEBUG=False)
class PartnerTownTests(TestCase):
    def test_set_town_and_public_list(self):
        from rest_framework.test import APIClient
        from .models import Town
        Town.objects.create(name='Rajampet')
        Town.objects.create(name='Kodur', status='planned')
        u = User.objects.create(full_name='DP', phone_number='9990000001', user_type='delivery_partner')
        dp = DeliveryPartner.objects.create(user=u, status='approved')
        self.assertEqual(APIClient().get('/api/towns/').data['towns'], ['Rajampet'])  # planned towns hidden
        c = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': csrf(c)}
        self.assertEqual(c.post(API + f'partners/{dp.id}/town/', {'town': 'Nowhere'}, format='json', **h).status_code, 400)
        r = c.post(API + f'partners/{dp.id}/town/', {'town': 'rajampet'}, format='json', **h)
        self.assertEqual(r.status_code, 200)
        u.refresh_from_db()
        self.assertEqual(u.town, 'Rajampet')
        self.assertTrue(AuditLog.objects.filter(action='partner_town_set').exists())
