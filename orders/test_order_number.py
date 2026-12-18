from django.test import TestCase
from django.utils import timezone

from users.models import User
from vendors.models import Vendor

from .models import Order, generate_order_number


class OrderNumberTests(TestCase):
    def shop(self, phone, name):
        u = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=u, shop_name=name, category='restaurant', phone_number='9', address='x', town='T')

    def test_short_daily_numbers_even_with_the_same_initials(self):
        a, b = self.shop('9100000001', 'Ravi Bakery'), self.shop('9100000002', 'Royal Biryani')
        buyer = User.objects.create(full_name='B', phone_number='9100000003', user_type='buyer')

        def place(shop):
            n = generate_order_number(vendor=shop)
            Order.objects.create(order_number=n, buyer=buyer, vendor=shop, subtotal=1, total_amount=1, delivery_address='x')
            return n.split('-')[-1]
        self.assertEqual([place(a), place(b), place(a), place(b)], ['RB001', 'RBA001', 'RB002', 'RBA002'])
        self.assertIn(timezone.localdate().strftime('%y%m%d'), generate_order_number(vendor=a))
