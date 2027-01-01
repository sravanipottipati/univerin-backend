"""Super Admin deletes a buyer account with no orders (founder, 29 Dec 2026)."""
from django.test import TestCase, override_settings

from users.models import User
from vendors.models import Vendor
from orders.models import Order
from .models import AuditLog
from .test_dashboard import API, signed_in
from .test_alerts_reports import csrf


@override_settings(DEBUG=False)
class BuyerDeleteTests(TestCase):
    def setUp(self):
        self.b = User.objects.create(full_name='Wrong Signup', phone_number='9981180765', user_type='buyer')

    def post(self, c, u, reason='Wants to join as a delivery partner'):
        return c.post(API + f'buyers/{u.id}/delete/', {'reason': reason}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    def test_super_admin_deletes_and_number_is_free(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertTrue(c.get(API + f'buyers/{self.b.id}/').data['can_delete'])
        self.assertEqual(self.post(c, self.b, reason='').status_code, 400)
        self.assertEqual(self.post(c, self.b).status_code, 200)
        self.b.refresh_from_db()
        self.assertTrue(self.b.is_deleted)
        self.assertIsNone(self.b.phone_number)
        self.assertTrue(AuditLog.objects.filter(action='buyer_delete').exists())
        User.objects.create(full_name='Rider', phone_number='9981180765', user_type='delivery_partner')

    def test_other_admins_cannot(self):
        c = signed_in('town_admin', scope_all=True)
        self.assertIn(self.post(c, self.b).status_code, (403, 404))
        self.b.refresh_from_db()
        self.assertFalse(self.b.is_deleted)

    def test_buyer_with_a_running_order_is_kept(self):
        u = User.objects.create(full_name='O', phone_number='9100066666', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        Order.objects.create(buyer=self.b, vendor=v, total_amount=100, delivery_address='x')
        r = self.post(signed_in('super_admin', scope_all=True), self.b)
        self.assertEqual(r.status_code, 400)
        self.b.refresh_from_db()
        self.assertFalse(self.b.is_deleted)

    def test_buyer_with_past_orders_is_closed_and_orders_stay(self):
        """Founder, 1 Jan 2027: the buyer wants to join as a seller with the same number."""
        u = User.objects.create(full_name='O', phone_number='9100066667', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        o = Order.objects.create(buyer=self.b, vendor=v, total_amount=50, delivery_address='x', status='delivered')
        r = self.post(signed_in('super_admin', scope_all=True), self.b, reason='Joining as a seller')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['kept_orders'])
        self.b.refresh_from_db()
        self.assertTrue(self.b.is_deleted)
        self.assertFalse(self.b.is_active)
        self.assertIsNone(self.b.phone_number)
        self.assertEqual(self.b.full_name, 'Wrong Signup')
        self.assertTrue(Order.objects.filter(id=o.id, buyer=self.b).exists())
        self.assertTrue(AuditLog.objects.filter(action='buyer_close').exists())
        User.objects.create(full_name='Seller', phone_number='9981180765', user_type='vendor')
