"""Scheduled orders (25 Dec 2026)."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor

from . import schedule
from .auto_cancel import cancel_unaccepted_orders
from .models import Order, RazorpayCheckout

IST = ZoneInfo('Asia/Kolkata')
MORNING = datetime(2026, 12, 26, 8, 0, tzinfo=IST)     # shop opens 11 AM, closes 10 PM, break 3-5 PM


class ScheduleTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000901', user_type='buyer')
        u = User.objects.create(full_name='S', phone_number='9000000902', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='Sched Shop', category='restaurant', phone_number='9', address='x', town='T',
                                          status='approved', is_open=True, opening_time='11:00 AM', closing_time='10:00 PM',
                                          breaks=[{'start': '3:00 PM', 'end': '5:00 PM'}], bank_account_number='1234567890',
                                          bank_ifsc_code='TEST0001234', latitude=D('17.385'), longitude=D('78.4867'))
        self.meal = Product.objects.create(vendor=self.shop, name='Meal', price=D('200'))

    def test_slots_inside_hours_and_not_in_break(self):
        got = schedule.slots(self.shop, now=MORNING)
        times = {(t.date().day, t.strftime('%H:%M')) for t in got}
        self.assertNotIn((26, '11:00'), times)            # kitchen would have to start before opening
        self.assertIn((26, '11:45'), times)
        self.assertNotIn((26, '15:30'), times)            # break
        self.assertNotIn((26, '17:15'), times)            # cooking would start in the break
        self.assertIn((26, '17:45'), times)
        self.assertNotIn((26, '22:15'), times)
        self.assertIn((27, '13:00'), times)               # tomorrow
        self.assertTrue(all(t.minute % 15 == 0 for t in got))
        with self.assertRaises(ValueError):
            schedule.check(self.shop, '2026-12-26T15:30:00+05:30', now=MORNING)
        self.assertEqual(schedule.check(self.shop, '2026-12-26T13:00:00+05:30', now=MORNING).hour, 13)

    def make(self, when, status='placed'):
        return Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('100'), delivery_address='x',
                                    status=status, scheduled_for=when)

    @patch('orders.views.create_notification')
    @patch('orders.refund_service.transition_order_with_refund')
    def test_normal_auto_cancel_skips_scheduled_and_missed_ones_are_cancelled(self, transition, _n):
        transition.side_effect = lambda oid, **kw: Order.objects.filter(pk=oid).update(status='cancelled') and Order.objects.get(pk=oid)
        o = self.make(timezone.now() + timedelta(hours=5))
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(minutes=30))
        with patch('orders.auto_cancel.transition_order_with_refund', transition):
            self.assertEqual(cancel_unaccepted_orders(), 0)
        self.assertEqual(schedule.cancel_missed(), 0)
        self.assertEqual(schedule.cancel_missed(now=timezone.now() + timedelta(hours=4, minutes=20)), 1)

    @patch('orders.views.create_notification')
    def test_kitchen_reminder_once_at_cook_time(self, note):
        o = self.make(timezone.now() + timedelta(minutes=50), status='accepted')
        self.assertEqual(schedule.remind_kitchens(), 0)                                # cook at T-35
        self.assertEqual(schedule.remind_kitchens(now=timezone.now() + timedelta(minutes=20)), 1)
        self.assertEqual(schedule.remind_kitchens(now=timezone.now() + timedelta(minutes=25)), 0)
        self.assertTrue(Order.objects.get(pk=o.pk).scheduled_reminded_at)

    def test_no_rider_search_before_time(self):
        from .dispatch_service import create_next_delivery_offer
        o = self.make(timezone.now() + timedelta(hours=3), status='accepted')
        with patch('orders.dispatch_service.find_nearby_delivery_partners') as find:
            self.assertIsNone(create_next_delivery_offer(o.id))
            find.assert_not_called()
        self.assertTrue(schedule.too_early_to_dispatch(o))
        self.assertFalse(schedule.too_early_to_dispatch(o, now=timezone.now() + timedelta(hours=2, minutes=40)))

    @override_settings(SCHEDULED_ORDERS_ENABLED=False, SCHEDULED_ORDERS_TEST_PHONES=('9000000901',))
    @patch('orders.payment_views.get_razorpay_client')
    def test_payment_carries_the_time_and_order_keeps_it(self, get_client):
        get_client.return_value = MagicMock(order=MagicMock(create=MagicMock(return_value={'id': 'order_s1'})))
        c = APIClient(); c.force_authenticate(self.buyer)
        slot = schedule.slots(self.shop)[0]
        body = {'vendor_id': str(self.shop.pk), 'delivery_address': 'x', 'delivery_latitude': 17.395, 'delivery_longitude': 78.4867,
                'items': [{'product_id': str(self.meal.pk), 'quantity': 1}], 'scheduled_for': slot.isoformat()}
        r = c.post('/api/orders/payment/create-razorpay/', body, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        checkout = RazorpayCheckout.objects.get()
        from .payment_views import _create_order_from_verified_checkout
        with patch('orders.views.create_notification'):
            self.assertEqual(_create_order_from_verified_checkout(checkout, 'order_s1', 'pay_s1', self.buyer).status_code, 201)
        o = Order.objects.get()
        self.assertEqual(o.scheduled_for, slot)
        d = c.get(f'/api/orders/{o.id}/').data['schedule']
        self.assertEqual(d['scheduled_for'], slot.isoformat())
        body['scheduled_for'] = '2020-01-01T10:00:00+05:30'
        self.assertEqual(c.post('/api/orders/payment/create-razorpay/', body, format='json').status_code, 400)
        stranger = User.objects.create(full_name='X', phone_number='9000000999', user_type='buyer')
        c.force_authenticate(stranger)
        body['scheduled_for'] = slot.isoformat()
        self.assertEqual(c.post('/api/orders/payment/create-razorpay/', body, format='json').status_code, 403)
        self.assertFalse(c.get(f'/api/orders/schedule/{self.shop.pk}/').data['enabled'])


class ScheduledRetryTests(TestCase):
    def test_old_scheduled_order_is_retried_at_its_time(self):
        from .dispatch_service import _scheduled_due
        b = User.objects.create(full_name='B', phone_number='9000000911', user_type='buyer')
        u = User.objects.create(full_name='S', phone_number='9000000912', user_type='vendor')
        shop = Vendor.objects.create(user=u, shop_name='R', category='restaurant', phone_number='9', address='x', town='T', status='approved')
        soon = Order.objects.create(buyer=b, vendor=shop, total_amount=D('1'), delivery_address='x', status='accepted', scheduled_for=timezone.now() + timedelta(minutes=20))
        Order.objects.create(buyer=b, vendor=shop, total_amount=D('1'), delivery_address='x', status='accepted', scheduled_for=timezone.now() + timedelta(hours=3))
        Order.objects.filter(pk=soon.pk).update(created_at=timezone.now() - timedelta(hours=5))
        self.assertEqual(_scheduled_due(30), [soon.id])
