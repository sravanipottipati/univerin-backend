"""Why is my order late? (25 Dec 2026)"""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Vendor

from .late import delay
from .models import Order


class LateTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000951', user_type='buyer')
        u = User.objects.create(full_name='S', phone_number='9000000952', user_type='vendor')
        self.rider = User.objects.create(full_name='R', phone_number='9000000953', user_type='delivery_partner')
        self.shop = Vendor.objects.create(user=u, shop_name='L', category='restaurant', phone_number='9', address='x', town='T',
                                          status='approved', latitude=D('17.385'), longitude=D('78.4867'))
        self.now = timezone.now()

    def order(self, minutes_ago, **kw):
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('100'), delivery_address='x',
                                 delivery_latitude=D('17.395'), delivery_longitude=D('78.4867'), **kw)
        Order.objects.filter(pk=o.pk).update(created_at=self.now - timedelta(minutes=minutes_ago))
        return Order.objects.get(pk=o.pk)

    def test_waiting_for_shop(self):
        self.assertIsNone(delay(self.order(2), now=self.now))
        d = delay(self.order(6), now=self.now)
        self.assertEqual((d['reason'], d['minutes']), ('waiting_shop', 4))

    def test_on_time_says_nothing_then_finding_rider(self):
        o = self.order(5, status='accepted', accepted_at=self.now - timedelta(minutes=5), prep_minutes=20)
        self.assertIsNone(delay(o, now=self.now))
        o = self.order(30, status='preparing', accepted_at=self.now - timedelta(minutes=30), prep_minutes=20)
        self.assertEqual(delay(o, now=self.now)['reason'], 'finding_rider')

    def test_rider_waiting_for_food_and_almost_there(self):
        o = self.order(40, status='preparing', accepted_at=self.now - timedelta(minutes=40), prep_minutes=20,
                       delivery_partner=self.rider, dp_status='arrived_at_shop')
        self.assertEqual(delay(o, now=self.now)['reason'], 'kitchen_busy')
        o = self.order(60, status='dispatched', accepted_at=self.now - timedelta(minutes=60), prep_minutes=20,
                       delivery_partner=self.rider, dp_status='picked_up')
        with patch('orders.batching.shared_ride', return_value=None):
            self.assertEqual(delay(o, now=self.now)['reason'], 'almost_there')
        with patch('orders.batching.shared_ride', return_value=(6, 1)):
            self.assertEqual(delay(o, now=self.now), {'reason': 'other_drop', 'minutes': 6})

    def test_delivered_and_scheduled_are_not_late(self):
        self.assertIsNone(delay(self.order(90, status='delivered'), now=self.now))
        o = self.order(90, status='accepted', scheduled_for=self.now + timedelta(hours=2))
        self.assertIsNone(delay(o, now=self.now))

    def test_switch_on_order_detail(self):
        o = self.order(6)
        c = APIClient(); c.force_authenticate(self.buyer)
        with override_settings(DELAY_INFO_ENABLED=False, DELAY_INFO_TEST_PHONES=()):
            self.assertIsNone(c.get(f'/api/orders/{o.id}/').data['delay'])
        with override_settings(DELAY_INFO_ENABLED=False, DELAY_INFO_TEST_PHONES=('9000000951',)):
            self.assertEqual(c.get(f'/api/orders/{o.id}/').data['delay']['reason'], 'waiting_shop')
