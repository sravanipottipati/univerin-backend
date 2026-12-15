"""Sellers and partners see exactly what the settlement pays (founder, 15 Dec 2026)."""
from datetime import timedelta
from decimal import Decimal as D
from io import BytesIO

import openpyxl
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.settlements import create_settlement
from billing.models import OrderPricingBreakdown, PartnerEarning, Settlement
from orders.models import Order
from users.models import User
from vendors.models import Vendor


def breakdown(order, model, settlement, **kw):
    zero = {f.name: D('0') for f in OrderPricingBreakdown._meta.fields
            if f.get_internal_type() == 'DecimalField' and not f.has_default()}
    return OrderPricingBreakdown.objects.create(order=order, rules_version='t', engine_version='2', pricing_model=model,
                                                **{**zero, 'restaurant_settlement': settlement, **kw})


class EarningsMatchSettlementTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9930000001', user_type='buyer')
        self.owner = User.objects.create(full_name='O', phone_number='9930000002', user_type='vendor')
        self.rider = User.objects.create(full_name='R', phone_number='9930000003', user_type='delivery_partner')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        self.now = timezone.now()
        self.old = self.order(subtotal=D('150'), commission_amount=D('15'), tcs_amount=D('1.50'), payment_mode='cod')
        self.b = self.order(subtotal=D('400'), commission_amount=D('80'))
        breakdown(self.b, 'B', D('308.80'), food_taxable_value=D('400'), commission=D('40'), commission_gst=D('7.20'),
                  delivery_contribution=D('40'), restaurant_tds=D('4'), partner_compensation=D('45'))
        self.a = self.order(subtotal=D('250'), commission_amount=D('50'))          # buyer price, seller's own price is 200
        breakdown(self.a, 'A', D('198'), seller_food_value=D('200'), restaurant_tds=D('2'), partner_compensation=D('30'))
        self.expected = D('130.80') + D('308.80') + D('198')
        self.c = APIClient(); self.c.force_authenticate(self.owner)

    def order(self, days_ago=0, **kw):
        kw.setdefault('payment_mode', 'online')
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('500'), delivery_fee=D('25'), status='delivered',
                                 dp_status='delivered', delivery_address='x', delivery_partner=self.rider, payment_status='paid', **kw)
        Order.objects.filter(pk=o.pk).update(delivered_at=self.now - timedelta(days=days_ago))
        return o

    def settle(self, kind, paid=True):
        day = timezone.localdate()
        s = create_settlement(kind, day, day, None, 'test')
        s.status = 'approved'; s.save()
        if paid:
            s.lines.update(status='paid', paid_at=self.now, payment_ref='UTR1')
        return s.lines.get()

    def test_every_seller_figure_equals_the_settlement(self):
        rows = {r['id']: r for r in self.c.get('/api/orders/vendor/').data['orders']}
        self.assertEqual([rows[str(o.id)]['restaurant_settlement'] for o in (self.old, self.b, self.a)], ['130.80', '308.80', '198.00'])
        for r in rows.values():
            e = {k: D(r['earning'][k]) for k in ('food', 'commission', 'commission_gst', 'delivery_share', 'tax', 'you_get')}
            self.assertEqual(e['food'] - e['commission'] - e['commission_gst'] - e['delivery_share'] - e['tax'], e['you_get'])
        w = self.c.get('/api/wallet/summary/').data
        self.assertEqual((D(str(w['total_earnings'])), D(w['periods']['today']['you_get'])), (self.expected, self.expected))
        self.assertEqual(self.settle(Settlement.KIND_RESTAURANT, paid=False).amount, self.expected)

    def test_paid_means_the_bank_transfer(self):
        w = self.c.get('/api/wallet/summary/').data                      # buyers have paid, the restaurant has not been
        self.assertEqual((w['settled_amount'], D(str(w['pending_settlement']))), (0.0, self.expected))
        self.assertEqual(self.c.get('/api/wallet/transactions/').data['transactions'], [])
        self.settle(Settlement.KIND_RESTAURANT)
        w = self.c.get('/api/wallet/summary/').data
        self.assertEqual((D(str(w['settled_amount'])), w['pending_settlement']), (self.expected, 0.0))
        t = self.c.get('/api/wallet/transactions/').data['transactions'][0]
        self.assertEqual((t['amount'], t['status'], t['reference'], t['orders']), (str(self.expected), 'settled', 'UTR1', 3))

    def test_period_uses_the_delivery_day(self):
        self.order(days_ago=10, subtotal=D('100'), commission_amount=D('10'))
        p = self.c.get('/api/wallet/summary/').data['periods']
        self.assertEqual((p['today']['orders'], p['week']['orders'], p['month']['orders']), (3, 3, 4))

    def test_excel_total(self):
        d = timezone.localdate()
        r = self.c.get(f'/api/invoices/export/seller/?month={d.month}&year={d.year}')
        self.assertEqual(r.status_code, 200)
        cells = [c.value for row in openpyxl.load_workbook(BytesIO(r.content)).active.iter_rows() for c in row]
        self.assertIn(f'Rs.{self.expected}', cells)

    def test_buyers_never_see_the_sellers_money(self):
        c = APIClient(); c.force_authenticate(self.buyer)
        self.assertNotIn('earning', c.get(f'/api/orders/{self.a.id}/').data)
        self.assertEqual(self.c.get(f'/api/orders/{self.a.id}/').data['earning']['you_get'], '198.00')

    def test_partner_balance_equals_the_settlement(self):
        PartnerEarning.objects.create(order=self.b, partner=self.rider, base_pay=D('45'), incentive=D('10'), total=D('55'), delivered_at=self.now)
        c = APIClient(); c.force_authenticate(self.rider)
        e = c.get('/api/dp/earnings/').data
        self.assertEqual((e['unpaid_pay'], e['cash_in_hand'], e['today_deliveries']), ('105.00', '500.00', 3))
        line = self.settle(Settlement.KIND_PARTNER)
        self.assertEqual(D(e['balance']), line.amount)
        self.assertEqual(c.get('/api/dp/earnings/').data['balance'], '0.00')
