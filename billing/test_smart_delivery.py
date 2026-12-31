"""Smart delivery fees behind SMART_DELIVERY_FEES (founder, 31 Dec 2026)."""
from dataclasses import replace
from decimal import Decimal as D

from django.test import SimpleTestCase, override_settings

from billing.config import rules_from_config
from billing.engine import LineItem, MODEL_A, calculate

ON = dict(SMART_DELIVERY_FEES=True, DELIVERY_UP_TO_10KM=True, RIDER_PAY_FOOD_SHARE_ONLY=True)


def bill(food, km, model=None):
    rules = rules_from_config(None)
    if model:
        rules = replace(rules, pricing_model=model)
    return calculate([LineItem(D(str(food)), 1)], D(str(km)), rules)


@override_settings(**ON)
class SmartDeliveryTests(SimpleTestCase):
    def test_near_small_order_pays_ten_a_km_to_the_partner(self):
        b = bill(150, '3')
        self.assertFalse(b.free_delivery)
        self.assertEqual(b.customer_delivery_fee, D('30.00'))
        self.assertEqual(b.partner_compensation, D('45.00'))          # 15 share + 30 fee

    def test_near_from_199_is_free_with_minimum_25(self):
        b = bill(199, '4')
        self.assertTrue(b.free_delivery)
        self.assertEqual(b.customer_delivery_fee, D('0.00'))
        self.assertEqual(b.partner_compensation, D('25.00'))          # 19.90 share + 5.10 from UNIVERIN
        plain = bill(199, '4')
        self.assertEqual(plain.univerin_revenue, b.univerin_revenue)
        self.assertEqual(b.univerin_revenue, D('19.90') + D('10.00') - D('5.10'))

    def test_tiny_distance_still_gets_minimum(self):
        b = bill(100, '0.5')
        self.assertEqual(b.customer_delivery_fee, D('5.00'))
        self.assertEqual(b.partner_compensation, D('25.00'))          # 10 + 5 + 10 top-up

    def test_six_to_eight_km(self):
        self.assertEqual(bill(300, 7).customer_delivery_fee, D('70.00'))
        self.assertEqual(bill(300, 7).partner_compensation, D('100.00'))
        b = bill(499, 7)
        self.assertTrue(b.free_delivery)
        self.assertEqual(b.partner_compensation, D('49.90'))

    def test_eight_to_ten_km(self):
        self.assertEqual(bill(600, 9).customer_delivery_fee, D('90.00'))
        self.assertTrue(bill(1000, 8.5).free_delivery)
        self.assertEqual(bill(1000, 8.5).partner_compensation, D('100.00'))

    def test_model_a_follows_the_same_rule(self):
        b = bill(100, 3, MODEL_A)            # buyer price 125 < 199
        self.assertEqual(b.customer_delivery_fee, D('30.00'))
        self.assertEqual(b.partner_compensation, D('40.00'))          # 10 allocation + 30


class SmartDeliveryOffTests(SimpleTestCase):
    def test_off_is_unchanged(self):
        b = bill(150, 3)
        self.assertEqual(b.customer_delivery_fee, D('30.00'))
        self.assertEqual(b.partner_compensation, D('45.00'))           # share + band fee, as before
        self.assertTrue(bill(350, 3).free_delivery)
        self.assertFalse(bill(349, 3).free_delivery)
