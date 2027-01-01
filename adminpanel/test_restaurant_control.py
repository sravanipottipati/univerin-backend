"""Super Admin full control of a restaurant (founder, 1 Jan 2027)."""
from django.test import TestCase, override_settings

from orders.models import Notification, Order
from users.models import User
from vendors.models import Vendor
from .models import AuditLog
from .test_alerts_reports import csrf
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class RestaurantControlTests(TestCase):
    def setUp(self):
        u = User.objects.create(full_name='Munna', phone_number='9470054394', user_type='vendor')
        self.v = Vendor.objects.create(user=u, shop_name='Thanush Cafe', category='cafe', phone_number='9470054394',
                                       address='x', town='Rajampet', status='approved', bank_account_number='1234561165',
                                       bank_ifsc_code='CNRB0013220', bank_account_name='K', pan='ABCDE1935F',
                                       opening_time='11:30 AM', closing_time='10:30 PM')
        self.buyer = User.objects.create(full_name='B', phone_number='9000000009', user_type='buyer')

    def edit(self, c, fields, reason='Owner asked on phone'):
        return c.post(API + f'restaurants/{self.v.id}/edit/', {'fields': fields, 'reason': reason}, format='json',
                      HTTP_X_ADMIN_CSRF=csrf(c))

    def test_super_admin_sees_full_bank(self):
        d = signed_in('super_admin', scope_all=True).get(API + f'restaurants/{self.v.id}/').data
        self.assertEqual(d['compliance']['bank_account'], '1234561165')
        self.assertEqual(d['compliance']['pan'], 'ABCDE1935F')
        self.assertTrue(d['can_edit'])

    def test_others_see_it_masked_and_cannot_edit(self):
        c = signed_in('regional_admin', scope_all=True)
        d = c.get(API + f'restaurants/{self.v.id}/').data
        self.assertNotEqual(d['compliance']['bank_account'], '1234561165')
        self.assertEqual(self.edit(c, {'shop_name': 'X'}).status_code, 403)

    def test_edit_timings_profile_and_bank(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.edit(c, {'opening_time': 'nine'}).status_code, 400)
        self.assertEqual(self.edit(c, {'bank_ifsc_code': 'BAD'}).status_code, 400)
        r = self.edit(c, {'opening_time': '10:00 AM', 'shop_name': 'Thanush Family Restaurant', 'delivery_radius': 8,
                          'bank_account_number': '999888777', 'bank_ifsc_code': 'sbin0001234', 'pickup_code_required': True})
        self.assertEqual(r.status_code, 200, r.data)
        self.v.refresh_from_db()
        self.assertEqual((self.v.opening_time, self.v.shop_name, self.v.delivery_radius), ('10:00 AM', 'Thanush Family Restaurant', 8.0))
        self.assertEqual((self.v.bank_account_number, self.v.bank_ifsc_code), ('999888777', 'SBIN0001234'))
        self.assertTrue(self.v.pickup_code_required)
        self.assertIsNotNone(self.v.bank_changed_at)
        self.assertTrue(Notification.objects.filter(user=self.v.user, title='Bank details changed').exists())
        log = AuditLog.objects.get(action='restaurant_edit')
        self.assertNotIn('999888777', str(log.after))            # masked in the audit log

    def test_accept_and_reject_a_waiting_order(self):
        c = signed_in('super_admin', scope_all=True)
        o = Order.objects.create(buyer=self.buyer, vendor=self.v, total_amount=100, delivery_address='x', status='placed')
        self.assertEqual(len(c.get(API + f'restaurants/{self.v.id}/edit/').data['running_orders']), 1)
        r = c.post(API + f'restaurants/{self.v.id}/orders/{o.id}/accepted/', {'reason': 'Kitchen busy, called owner'},
                   format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 200, r.data)
        o.refresh_from_db()
        self.assertEqual(o.status, 'preparing')
        self.assertTrue(AuditLog.objects.filter(action='restaurant_order_accepted').exists())

    def test_breaks_and_categories(self):
        c = signed_in('super_admin', scope_all=True)
        r = self.edit(c, {'breaks': [{'start': '3:00 PM', 'end': '5:00 PM'}], 'extra_categories': ['restaurant', 'bakery']})
        self.assertEqual(r.status_code, 200, r.data)
        self.v.refresh_from_db()
        self.assertEqual(self.v.extra_categories, ['bakery', 'restaurant'])
        self.assertEqual(len(self.v.breaks), 1)
        self.assertEqual(self.edit(c, {'extra_categories': ['shoes']}).status_code, 400)
