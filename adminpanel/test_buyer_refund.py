from decimal import Decimal

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from orders.models import Notification, Order, Refund
from users.models import User
from vendors.models import Vendor

from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class BuyerRefundTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Kiran', phone_number='9500000001', user_type='buyer')
        owner = User.objects.create(full_name='Owner', phone_number='9500000002', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Nellore')
        self.order = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('620'), status='delivered',
                                          delivery_address='x', payment_mode='cod')
        self.app = APIClient()
        self.app.force_authenticate(self.buyer)

    def my_order(self):
        return [o for o in self.app.get('/api/orders/mine/').data['orders'] if o['id'] == str(self.order.id)][0]

    def test_buyer_sees_request_then_approval_and_gets_notified(self):
        self.assertIsNone(self.my_order()['refund'])
        self.assertFalse(self.my_order()['has_return'])
        refund = Refund.objects.create(order=self.order, requested_by=self.buyer, reason='Cold food', status='requested')
        o = self.my_order()
        self.assertTrue(o['has_return'])  # Return button hides
        self.assertEqual(o['refund']['stage'], 'requested')

        admin = signed_in('super_admin', scope_all=True)
        r = admin.post(API + f'refunds/{refund.id}/approve/', {'amount': '300', 'reason': 'Internal: called restaurant, confirmed'},
                       format='json', HTTP_X_ADMIN_CSRF=csrf(admin))
        self.assertEqual(r.status_code, 200)
        o = self.my_order()
        self.assertEqual(o['refund']['stage'], 'approved')
        self.assertEqual(o['refund']['amount'], '300.00')
        self.assertNotIn('Internal', str(o))
        n = Notification.objects.get(user=self.buyer, type='refund')
        self.assertIn('₹300', n.message)
        self.assertIn('UPI', n.message)  # cash order

    def test_rejected_message_hides_admin_reason(self):
        refund = Refund.objects.create(order=self.order, requested_by=self.buyer, reason='Cold food', status='requested')
        admin = signed_in('super_admin', scope_all=True)
        admin.post(API + f'refunds/{refund.id}/reject/', {'reason': 'Buyer abused staff, no refund'},
                   format='json', HTTP_X_ADMIN_CSRF=csrf(admin))
        self.assertEqual(self.my_order()['refund']['stage'], 'not_approved')
        n = Notification.objects.get(user=self.buyer, type='refund')
        self.assertNotIn('abused', n.message)

    def test_order_list_query_count_does_not_grow(self):
        for _ in range(10):
            o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('100'), status='delivered',
                                     delivery_address='x', payment_mode='cod')
            Refund.objects.create(order=o, requested_by=self.buyer, reason='x', status='requested')
        with CaptureQueriesContext(connection) as q:
            self.app.get('/api/orders/mine/')
        self.assertLess(len(q), 15)
