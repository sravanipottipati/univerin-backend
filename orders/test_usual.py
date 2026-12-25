"""'Your usual' suggestions (25 Dec 2026)."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor

from .models import Order, OrderItem
from .usual import suggestions

IST = ZoneInfo('Asia/Kolkata')
SUNDAY_1PM = datetime(2026, 12, 27, 13, 0, tzinfo=IST)


class UsualTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000801', user_type='buyer')
        u = User.objects.create(full_name='S', phone_number='9000000802', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='Biryani House', category='restaurant', phone_number='9', address='x',
                                          town='Rajampet', status='approved', is_open=True)
        self.biryani = Product.objects.create(vendor=self.shop, name='Chicken Biryani', price=D('200'))
        self.tea = Product.objects.create(vendor=self.shop, name='Tea', price=D('10'))

    def order(self, when, *items):
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('100'), delivery_address='x', status='delivered')
        Order.objects.filter(pk=o.pk).update(created_at=when)
        for p, q in items:
            OrderItem.objects.create(order=o, product=p, quantity=q, price=p.price)
        return o

    def test_sunday_lunch_habit(self):
        for weeks in (1, 2, 3):
            self.order(SUNDAY_1PM - timedelta(weeks=weeks), (self.biryani, 2))
        self.order(SUNDAY_1PM - timedelta(days=3, hours=8), (self.tea, 1))      # once only: not a habit
        rows = suggestions(self.buyer, now=SUNDAY_1PM)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['items'][0]['name'], rows[0]['food_total'], rows[0]['times']), ('Chicken Biryani', '400.00', 3))
        self.assertEqual(rows[0]['why'], 'You often order this on Sundays')

    def test_hour_habit_and_wrong_time(self):
        for days in (1, 2, 4):
            self.order(SUNDAY_1PM - timedelta(days=days) + timedelta(hours=4), (self.tea, 1))   # 5 PM tea
        self.assertEqual(suggestions(self.buyer, now=SUNDAY_1PM), [])                          # 1 PM: not now
        rows = suggestions(self.buyer, now=SUNDAY_1PM + timedelta(hours=4))
        self.assertEqual(rows[0]['why'], 'You often order this around 5 PM')

    def test_closed_shop_or_missing_item_is_never_shown(self):
        for weeks in (1, 2):
            self.order(SUNDAY_1PM - timedelta(weeks=weeks), (self.biryani, 1))
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=False)
        self.assertEqual(suggestions(self.buyer, now=SUNDAY_1PM), [])
        Vendor.objects.filter(pk=self.shop.pk).update(is_open=True)
        Product.objects.filter(pk=self.biryani.pk).update(is_available=False)
        self.assertEqual(suggestions(self.buyer, now=SUNDAY_1PM), [])

    def test_switch(self):
        c = APIClient(); c.force_authenticate(self.buyer)
        with override_settings(USUAL_ENABLED=False, USUAL_TEST_PHONES=()):
            self.assertEqual(c.get('/api/orders/usual/').data, {'enabled': False, 'usual': []})
        with override_settings(USUAL_ENABLED=False, USUAL_TEST_PHONES=('9000000801',)):
            self.assertTrue(c.get('/api/orders/usual/').data['enabled'])
        self.assertEqual(APIClient().get('/api/orders/usual/').status_code, 401)
