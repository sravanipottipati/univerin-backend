"""Founder's finance document pricing behind DOC_PRICING (1 Jan 2027)."""
from dataclasses import replace
from decimal import Decimal as D

from django.test import TestCase, override_settings

from billing.config import rules_from_config
from billing.engine import LineItem, MODEL_A, NotServiceable, buyer_unit_price, calculate
from billing.models import PricingSettings

ON = dict(DOC_PRICING=True, SMART_DELIVERY_FEES=True, DELIVERY_UP_TO_10KM=True, RIDER_PAY_FOOD_SHARE_ONLY=True)


def bill(food, km, model=None):
    rules = rules_from_config(None)
    if model:
        rules = replace(rules, pricing_model=model)
    return calculate([LineItem(D(str(food)), 1)], D(str(km)), rules)


@override_settings(**ON)
class DocPricingModelB(TestCase):
    def test_document_example_small_order(self):
        b = bill(150, 3)                           # share 15, target MAX(15, 30, 25) = 30
        self.assertFalse(b.free_delivery)
        self.assertEqual(b.customer_delivery_fee, D('15.00'))     # only the shortfall
        self.assertEqual(b.partner_compensation, D('30.00'))
        self.assertEqual(b.delivery_subsidy, D('0.00'))
        self.assertEqual(b.rider_target, D('30.00'))

    def test_free_delivery_univerin_pays_the_shortfall(self):
        b = bill(200, 4)                           # share 20, target 40
        self.assertTrue(b.free_delivery)
        self.assertEqual(b.customer_delivery_fee, D('0.00'))
        self.assertEqual(b.partner_compensation, D('40.00'))
        self.assertEqual(b.delivery_subsidy, D('20.00'))
        self.assertEqual(b.mov_applied, D('199.00'))

    def test_rider_keeps_a_bigger_share(self):
        b = bill(600, 2)                           # share 60 > 20 and 25
        self.assertEqual(b.partner_compensation, D('60.00'))
        self.assertEqual(b.delivery_subsidy, D('0.00'))

    def test_minimum_25(self):
        b = bill(100, D('0.8'))                    # share 10, km 8 -> target 25
        self.assertEqual(b.customer_delivery_fee, D('15.00'))
        self.assertEqual(b.partner_compensation, D('25.00'))

    def test_far_bands_and_limit(self):
        self.assertFalse(bill(498, 7).free_delivery)
        self.assertTrue(bill(499, 7).free_delivery)
        self.assertFalse(bill(798, 9).free_delivery)
        b = bill(800, 9)                           # share 80 < 90 -> UNIVERIN adds 10
        self.assertEqual((b.customer_delivery_fee, b.partner_compensation, b.delivery_subsidy), (D('0.00'), D('90.00'), D('10.00')))
        with self.assertRaises(NotServiceable):
            bill(900, D('10.5'))

    def test_whole_rupees(self):
        b = bill(D('123.45'), D('3.33'))           # share 12.35, target 33.3 -> 33, fee 20.65 -> 21
        self.assertEqual(b.rider_target, D('33.00'))
        self.assertEqual(b.customer_delivery_fee, D('21.00'))
        self.assertEqual(b.customer_total, b.customer_total.quantize(D('1')))
        self.assertEqual(b.partner_compensation, D('33.00'))


@override_settings(**ON)
class DocPricingModelA(TestCase):
    def test_markup_20_and_whole_rupee_menu(self):
        rules = replace(rules_from_config(None), pricing_model=MODEL_A)
        self.assertEqual(buyer_unit_price(D('100'), rules), D('120.00'))
        self.assertEqual(buyer_unit_price(D('199'), rules), D('239.00'))      # 238.80 -> 239

    def test_model_a_document_example(self):
        b = bill(100, 3, MODEL_A)                  # buyer 120 < 199; share 10; target 30; fee 20
        self.assertEqual(b.food_value, D('120.00'))
        self.assertEqual(b.customer_delivery_fee, D('20.00'))
        self.assertEqual(b.partner_compensation, D('30.00'))
        self.assertEqual(b.restaurant_settlement, D('100.00'))
        b = bill(200, 3, MODEL_A)                  # buyer 240 >= 199: free; share 20; UNIVERIN adds 10
        self.assertTrue(b.free_delivery)
        self.assertEqual((b.partner_compensation, b.delivery_subsidy), (D('30.00'), D('10.00')))

    def test_admin_settings_are_used(self):
        PricingSettings.objects.create(version=1, markup_rate=D('25'), rider_rate=D('12'), rider_minimum=D('30'),
                                       rider_per_km=D('12'), mov_bands=[['5', '299']], round_rupee=False)
        b = bill(100, 3, MODEL_A)                  # buyer 125; share 12; target MAX(12, 36, 30) = 36
        self.assertEqual(b.food_value, D('125.00'))
        self.assertEqual(b.customer_delivery_fee, D('24.00'))
        with self.assertRaises(NotServiceable):
            bill(100, 6, MODEL_A)


class DocPricingOff(TestCase):
    def test_off_nothing_changes(self):
        b = bill(150, 3)
        self.assertEqual(b.customer_delivery_fee, D('30.00'))
        self.assertEqual(b.round_off, D('0.00'))
