"""Billing phase 1: the founder's test cases A to F, plus rounding and safety checks."""
from decimal import Decimal as D

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from billing.engine import (
    DELIVERY_VALUE_FEE_ONLY, Discounts, LineItem, NotServiceable, PricingRules,
    calculate, delivery_band,
)


def order(food, km='3'):
    return calculate([LineItem(D(food), 1)], D(km))


def balances(b):
    """Every rupee the customer pays goes to exactly one place."""
    paid_out = (b.restaurant_settlement + b.restaurant_tds + b.partner_compensation
                + b.gst_liability + b.univerin_revenue)
    return paid_out == b.customer_total


class TestA_BelowMOV(SimpleTestCase):
    def test_rs300_order_at_3km(self):
        b = order('300')
        self.assertEqual(b.food_value, D('300.00'))
        self.assertEqual(b.restaurant_gst, D('15.00'))
        self.assertEqual(b.commission, D('30.00'))
        self.assertEqual(b.commission_gst, D('5.40'))
        self.assertEqual(b.delivery_contribution, D('30.00'))
        self.assertEqual(b.customer_delivery_fee, D('30.00'))
        self.assertEqual(b.delivery_taxable_value, D('60.00'))
        self.assertEqual(b.delivery_gst, D('3.00'))
        self.assertEqual(b.platform_fee, D('10.00'))
        self.assertEqual(b.platform_gst, D('1.80'))
        self.assertEqual(b.customer_total, D('359.80'))
        self.assertEqual(b.partner_compensation, D('60.00'))
        self.assertEqual(b.restaurant_settlement, D('234.60'))
        self.assertTrue(balances(b))


class TestB_AboveMOV(SimpleTestCase):
    def test_rs400_order_at_3km(self):
        b = order('400')
        self.assertEqual(b.restaurant_gst, D('20.00'))
        self.assertEqual(b.commission, D('40.00'))
        self.assertEqual(b.commission_gst, D('7.20'))
        self.assertEqual(b.delivery_contribution, D('40.00'))
        self.assertEqual(b.customer_delivery_fee, D('0.00'))
        self.assertEqual(b.delivery_taxable_value, D('40.00'))
        self.assertEqual(b.delivery_gst, D('2.00'))
        self.assertEqual(b.customer_total, D('433.80'))
        self.assertEqual(b.partner_compensation, D('40.00'))
        self.assertEqual(b.restaurant_settlement, D('312.80'))
        self.assertTrue(balances(b))


class TestC_DistanceBoundaries(SimpleTestCase):
    def test_bands(self):
        rules = PricingRules()
        for km, fee in [('0', '20'), ('2.00', '20'), ('2.01', '30'), ('4.00', '30'),
                        ('4.01', '40'), ('6.00', '40')]:
            self.assertEqual(delivery_band(D(km), rules)[1], D(fee), km)

    def test_beyond_6km_is_unavailable(self):
        with self.assertRaises(NotServiceable):
            delivery_band(D('6.01'), PricingRules())
        with self.assertRaises(NotServiceable):
            order('300', '6.01')


class TestD_MOVBoundaries(SimpleTestCase):
    def test_mov(self):
        cases = [('349.99', D('30.00')), ('350.00', D('0.00')), ('350.01', D('0.00'))]
        for food, fee in cases:
            b = order(food)
            self.assertEqual(b.customer_delivery_fee, fee, food)
            self.assertGreater(b.delivery_contribution, D('0'), food)
            self.assertTrue(balances(b), food)


class TestE_FreeDelivery(SimpleTestCase):
    def test_contribution_still_pays_partner(self):
        b = order('350')
        self.assertTrue(b.free_delivery)
        self.assertEqual(b.customer_delivery_fee, D('0.00'))
        self.assertEqual(b.delivery_contribution, D('35.00'))
        self.assertEqual(b.partner_compensation, D('35.00'))


class TestF_DiscountFunding(SimpleTestCase):
    items = [LineItem(D('400'), 1)]

    def test_restaurant_funded(self):
        b = calculate(self.items, D('3'), discounts=Discounts(restaurant_funded=D('40')))
        self.assertEqual(b.food_taxable_value, D('360.00'))
        self.assertEqual(b.commission, D('36.00'))
        self.assertEqual(b.restaurant_settlement, D('360.00') - D('36.00') - D('6.48') - D('36.00'))
        self.assertEqual(b.univerin_revenue, D('46.00'))
        self.assertTrue(balances(b))

    def test_univerin_funded(self):
        b = calculate(self.items, D('3'), discounts=Discounts(univerin_funded=D('40')))
        self.assertEqual(b.food_taxable_value, D('400.00'))
        self.assertEqual(b.restaurant_settlement, D('312.80'))   # restaurant paid in full
        self.assertEqual(b.customer_total, D('393.80'))
        self.assertEqual(b.univerin_revenue, D('10.00'))          # 40 + 10 - 40
        self.assertTrue(balances(b))

    def test_shared(self):
        b = calculate(self.items, D('3'),
                      discounts=Discounts(restaurant_funded=D('20'), univerin_funded=D('20')))
        self.assertEqual(b.food_taxable_value, D('380.00'))
        self.assertEqual(b.commission, D('38.00'))
        self.assertTrue(balances(b))

    def test_discount_cannot_exceed_food(self):
        with self.assertRaises(ValueError):
            calculate(self.items, D('3'), discounts=Discounts(restaurant_funded=D('401')))


class RoundingAndSafety(SimpleTestCase):
    def test_paise_rounding_half_up(self):
        b = calculate([LineItem(D('33.33'), 3)], D('1'))        # 99.99
        self.assertEqual(b.restaurant_gst, D('5.00'))           # 4.9995 -> 5.00
        self.assertEqual(b.commission_gst, D('1.80'))           # 9.999 -> 10.00 x 18%
        self.assertTrue(balances(b))

    def test_many_amounts_always_balance(self):
        for food in range(1, 2000, 7):
            for km in ('0.5', '3', '5.5'):
                b = calculate([LineItem(D(food) + D('0.37'), 1)], D(km))
                self.assertTrue(balances(b), (food, km))

    def test_fee_only_delivery_value(self):
        rules = PricingRules(delivery_value_method=DELIVERY_VALUE_FEE_ONLY)
        b = calculate([LineItem(D('400'), 1)], D('3'), rules=rules)
        self.assertEqual(b.delivery_taxable_value, D('0.00'))
        self.assertEqual(b.delivery_gst, D('0.00'))

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            calculate([], D('1'))
        with self.assertRaises(ValueError):
            calculate([LineItem(D('10'), 0)], D('1'))


class ConfigFromDatabase(TestCase):
    def test_only_approved_and_effective_rules_are_used(self):
        from datetime import timedelta
        from billing.config import active_config, rules_from_config
        from billing.models import DeliveryBand, PricingConfig

        self.assertIsNone(active_config())
        self.assertEqual(rules_from_config(None).version, 'default')

        now = timezone.now()
        PricingConfig.objects.create(version='draft', effective_from=now - timedelta(days=1))
        future = PricingConfig.objects.create(version='future', is_approved=True,
                                              effective_from=now + timedelta(days=1))
        live = PricingConfig.objects.create(version='v1', is_approved=True, mov=D('300'),
                                            effective_from=now - timedelta(hours=1))
        DeliveryBand.objects.create(config=live, up_to_km=D('3'), fee=D('25'))
        DeliveryBand.objects.create(config=live, up_to_km=D('6'), fee=D('35'))

        config = active_config()
        self.assertEqual(config.version, 'v1')
        rules = rules_from_config(config)
        self.assertEqual(rules.mov, D('300.00'))
        b = calculate([LineItem(D('200'), 1)], D('2.5'), rules=rules)
        self.assertEqual(b.customer_delivery_fee, D('25.00'))
        self.assertEqual(b.rules_version, 'v1')
        self.assertNotEqual(config.pk, future.pk)

    def test_switch_is_off_by_default(self):
        from billing.config import billing_v2_enabled
        self.assertFalse(billing_v2_enabled())
