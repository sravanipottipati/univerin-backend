from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from orders.auto_cancel import cancel_unaccepted_orders
from orders.models import Notification, Order, Refund
from users.models import User
from vendors.models import Vendor


class AutoCancelTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9970000001', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9970000002', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Rajampet')

    def order(self, minutes_ago, status='placed', mode='cod', **kw):
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('300'), status=status,
                                 delivery_address='x', payment_mode=mode, **kw)
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_ago))
        return o

    def test_cancels_only_old_placed_orders(self):
        old = self.order(11)
        fresh = self.order(5)
        accepted = self.order(30, status='accepted')
        self.assertEqual(cancel_unaccepted_orders(), 1)
        old.refresh_from_db(); fresh.refresh_from_db(); accepted.refresh_from_db()
        self.assertEqual((old.status, fresh.status, accepted.status), ('cancelled', 'placed', 'accepted'))
        self.assertEqual(Notification.objects.filter(order=old, type='order_cancelled').count(), 2)  # buyer + restaurant
        self.assertEqual(cancel_unaccepted_orders(), 0)  # never twice

    def test_online_order_gets_full_refund_reserved(self):
        o = self.order(12, mode='online', payment_status='paid', razorpay_order_id='order_X', razorpay_payment_id='pay_X')
        self.assertEqual(cancel_unaccepted_orders(), 1)
        r = Refund.objects.get(order=o)
        self.assertEqual(r.processing_state, 'reserved')
        self.assertEqual(r.amount_paise, 30000)
        self.assertIn('did not accept', r.reason)
        msg = Notification.objects.get(order=o, user=self.buyer).message
        self.assertIn('refund', msg)
