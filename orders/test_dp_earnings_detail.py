"""Rider earnings: longer periods and the last 10 days order by order (founder, 1 Jan 2027)."""
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import PartnerEarning
from orders.models import Order
from users.models import User
from vendors.models import Vendor


class EarningsDetailTests(TestCase):
    def test_periods_and_details(self):
        rider = User.objects.create(full_name='R', phone_number='9000000701', user_type='delivery_partner')
        buyer = User.objects.create(full_name='B', phone_number='9000000702', user_type='buyer')
        u = User.objects.create(full_name='V', phone_number='9000000703', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='Thanush', category='cafe', phone_number='9', address='x', town='T', status='approved')
        now = timezone.now()
        for days, pay in ((0, '30'), (3, '40'), (40, '50')):
            o = Order.objects.create(buyer=buyer, vendor=v, total_amount=200, subtotal=D('180'), delivery_address='x',
                                     status='delivered', dp_status='delivered', delivery_partner=rider,
                                     delivered_at=now - timedelta(days=days))
            PartnerEarning.objects.create(order=o, partner=rider, town='T', base_pay=D(pay), total=D(pay),
                                          delivered_at=now - timedelta(days=days))
        c = APIClient(); c.force_authenticate(rider)
        d = c.get('/api/dp/earnings/').data
        self.assertEqual(len(d['details']), 2)                       # only the last 10 days
        self.assertEqual(d['details'][0]['shop'], 'Thanush')
        self.assertEqual(d['details'][0]['food_value'], '180.00')
        self.assertEqual(d['periods']['one_year']['deliveries'], 3)
        self.assertEqual(D(d['periods']['one_year']['earnings']), D('120'))
        self.assertIn('last_year', d['periods'])
