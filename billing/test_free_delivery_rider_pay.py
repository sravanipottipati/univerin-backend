"""Launch offer: when delivery is free for the buyer, UNIVERIN pays the rider the band fee."""
from decimal import Decimal
from django.test import SimpleTestCase, override_settings

from billing.engine import LineItem, PricingRules, calculate, MODEL_A
from billing.config import rules_from_config

D = Decimal


class FreeDeliveryRiderPayTests(SimpleTestCase):
    def bill(self, food, km=3, **rules):
        return calculate([LineItem(unit_price=D(food), quantity=1)], km, PricingRules(**rules))

    def test_off_rider_gets_only_contribution(self):
        b = self.bill('200', mov=D('0'))
        self.assertEqual(b.customer_delivery_fee, D('0.00'))
        self.assertEqual(b.partner_compensation, D('20.00'))

    def test_on_rider_gets_contribution_plus_fee_and_univerin_pays_it(self):
        off = self.bill('200', mov=D('0'))
        on = self.bill('200', mov=D('0'), univerin_pays_free_delivery=True)
        self.assertEqual(on.customer_delivery_fee, D('0.00'))
        self.assertEqual(on.customer_total, off.customer_total)          # buyer pays the same
        self.assertEqual(on.restaurant_settlement, off.restaurant_settlement)
        self.assertEqual(on.partner_compensation, D('50.00'))            # 20 + 30 (3 km band)
        self.assertEqual(on.univerin_revenue, off.univerin_revenue - D('30.00'))

    def test_paid_delivery_is_unchanged(self):
        a = self.bill('200', mov=D('350'))
        b = self.bill('200', mov=D('350'), univerin_pays_free_delivery=True)
        self.assertEqual(a, b)
        self.assertEqual(b.partner_compensation, D('50.00'))

    def test_model_a_too(self):
        off = self.bill('200', mov=D('0'), pricing_model=MODEL_A)
        on = self.bill('200', mov=D('0'), pricing_model=MODEL_A, univerin_pays_free_delivery=True)
        self.assertEqual(on.partner_compensation - off.partner_compensation, D('30.00'))
        self.assertEqual(off.univerin_revenue - on.univerin_revenue, D('30.00'))
        self.assertEqual(on.customer_total, off.customer_total)

    def test_switch_reaches_the_rules(self):
        with override_settings(FREE_DELIVERY_RIDER_PAY_ENABLED=True):
            self.assertTrue(rules_from_config(None).univerin_pays_free_delivery)
        with override_settings(FREE_DELIVERY_RIDER_PAY_ENABLED=False):
            self.assertFalse(rules_from_config(None).univerin_pays_free_delivery)
