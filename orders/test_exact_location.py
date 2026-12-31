"""Founder, 31 Dec 2026: saved addresses keep the exact point; the rider can save it at the door."""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Order
from users.models import Address, User
from vendors.models import Vendor


class ExactLocationTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000088001', user_type='buyer')
        self.rider = User.objects.create(full_name='R', phone_number='9000088002', user_type='delivery_partner')
        o = User.objects.create(full_name='O', phone_number='9000088003', user_type='vendor')
        v = Vendor.objects.create(user=o, shop_name='S', category='restaurant', phone_number='9', address='x', town='Rajampet', status='approved')
        self.home = Address.objects.create(user=self.buyer, label='Home', full_address='12, Main road', town='Rajampet')
        self.order = Order.objects.create(buyer=self.buyer, vendor=v, total_amount=100, delivery_address='12, Main road',
                                          delivery_partner=self.rider, dp_status='arrived_at_buyer', status='dispatched')
        self.c = APIClient()

    def save_here(self, user=None, **body):
        self.c.force_authenticate(user or self.rider)
        return self.c.post(f'/api/dp/orders/{self.order.id}/exact-location/', {'latitude': 14.2011, 'longitude': 79.1702, 'accuracy': 8, **body}, format='json')

    def test_rider_saves_into_the_customers_address(self):
        r = self.save_here()
        self.assertEqual(r.status_code, 200, r.data)
        self.home.refresh_from_db()
        self.assertEqual((self.home.latitude, self.home.longitude, self.home.location_source), (14.2011, 79.1702, 'rider'))
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivery_latitude)                 # the order record itself is not changed

    def test_rules(self):
        self.assertEqual(self.save_here(accuracy=120).status_code, 400)          # GPS not exact
        self.assertEqual(self.save_here(user=self.buyer).status_code, 403)       # only partners
        Order.objects.filter(pk=self.order.pk).update(dp_status='accepted')
        self.assertEqual(self.save_here().status_code, 400)                      # not at the customer yet
        Order.objects.filter(pk=self.order.pk).update(dp_status='delivered', status='delivered', delivered_at=timezone.now() - timezone.timedelta(hours=3))
        self.assertEqual(self.save_here().status_code, 400)                      # too late

    def test_new_address_when_none_matches_and_buyer_api_keeps_point(self):
        Address.objects.all().delete()
        self.assertEqual(self.save_here().status_code, 200)
        a = Address.objects.get()
        self.assertEqual((a.label, a.location_source), ('Other', 'rider'))
        self.c.force_authenticate(self.buyer)
        r = self.c.post('/api/users/addresses/', {'label': 'Work', 'full_address': 'Shop 4', 'town': 'Rajampet', 'latitude': 14.3, 'longitude': 79.2}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['address']['latitude'], r.data['address']['location_source']), (14.3, 'map'))
        rows = self.c.get('/api/users/addresses/').data
        rows = rows['results'] if isinstance(rows, dict) and 'results' in rows else rows
        self.assertTrue(all('latitude' in x for x in rows))
