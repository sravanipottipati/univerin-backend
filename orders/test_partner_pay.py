"""Partner sees what they earn on offers and the active order (13 Dec 2026)."""
from decimal import Decimal as D

from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import IncentiveRule
from orders.models import Order
from orders.dp_views import partner_pay
from users.models import User
from vendors.models import Vendor


class PartnerPayTests(TestCase):
    def test_old_billing_fee_plus_bonus_and_earnings_week(self):
        owner = User.objects.create(full_name='O', phone_number='9970000001', user_type='vendor')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        buyer = User.objects.create(full_name='B', phone_number='9970000002', user_type='buyer')
        o = Order.objects.create(buyer=buyer, vendor=shop, total_amount=D('200'), delivery_fee=D('25'), delivery_address='x')
        IncentiveRule.objects.create(kind='rain', name='Rain', town='Kodur', amount=D('10'))
        pay = partner_pay(o)
        self.assertEqual({k: pay[k] for k in ('pay_base', 'pay_bonus', 'pay_total')}, {'pay_base': '25.00', 'pay_bonus': '10.00', 'pay_total': '35.00'})
        self.assertEqual(pay['pay_tip'], '0.00')
        dp = User.objects.create(full_name='R', phone_number='9970000003', user_type='delivery_partner')
        c = APIClient(); c.force_authenticate(dp)
        d = c.get('/api/dp/earnings/').data
        self.assertIn('week_earnings', d)
        self.assertEqual(d['recent'], [])
