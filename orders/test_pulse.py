from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import Order
from vendors.models import Vendor

User = get_user_model()


class VendorPulseTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(phone_number='9000000801', full_name='Buyer', user_type='buyer')
        self.seller = User.objects.create(phone_number='9000000802', full_name='Seller', user_type='vendor')
        self.vendor = Vendor.objects.create(user=self.seller, shop_name='Pulse Shop', category='restaurant',
                                            phone_number='9000000802', address='x', town='Rajampet')
        self.c = APIClient()
        self.c.force_authenticate(self.seller)

    def order(self, n, status='placed'):
        return Order.objects.create(order_number=f'UNI-P-{n}', buyer=self.buyer, vendor=self.vendor, status=status,
                                    total_amount=Decimal('100'), delivery_address='y', dp_status='unassigned')

    def test_counts_new_orders_and_last_change(self):
        r = self.c.get('/api/orders/vendor/pulse/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.data['count'], r.data['placed'], r.data['changed']), (0, 0, None))
        self.order(1); o = self.order(2, 'delivered')
        first = self.c.get('/api/orders/vendor/pulse/').data
        self.assertEqual((first['count'], first['placed']), (2, 1))
        o.status = 'cancelled'; o.save()
        self.assertNotEqual(self.c.get('/api/orders/vendor/pulse/').data['changed'], first['changed'])

    def test_only_sellers_and_only_their_shop(self):
        other = APIClient(); other.force_authenticate(self.buyer)
        self.assertEqual(other.get('/api/orders/vendor/pulse/').status_code, 400)
        self.assertEqual(APIClient().get('/api/orders/vendor/pulse/').status_code, 401)
