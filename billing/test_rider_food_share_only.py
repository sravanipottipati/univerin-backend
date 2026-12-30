"""Founder, 30 Dec 2026: riders get only the 10% food share (plus rider referral). Switch RIDER_PAY_FOOD_SHARE_ONLY."""
from datetime import time
from decimal import Decimal as D

from django.test import TestCase, override_settings

from billing.config import rules_from_config
from billing.engine import MODEL_A, LineItem, PricingRules, calculate
from billing.incentives import incentives_for
from billing import monthly, session_bonus
from billing.models import IncentiveRule
from users.models import User


class FoodShareOnly(TestCase):
    def bill(self, food='200', km=5, **rules):
        return calculate([LineItem(unit_price=D(food), quantity=1)], km, PricingRules(**rules))

    def test_rider_gets_only_10_percent_at_any_distance(self):
        for km in (1, 3, 5.5):
            for mov in (D('0'), D('350')):                      # free delivery or a paid delivery fee
                for extra in (False, True):                     # even with the free-delivery top-up switch on
                    b = self.bill(km=km, mov=mov, rider_food_share_only=True, univerin_pays_free_delivery=extra)
                    self.assertEqual(b.partner_compensation, D('20.00'))
        paid = self.bill(mov=D('350'), rider_food_share_only=True)
        old = self.bill(mov=D('350'))
        self.assertEqual(paid.customer_total, old.customer_total)                # the buyer pays the same
        self.assertEqual(paid.restaurant_settlement, old.restaurant_settlement)  # the restaurant gets the same
        self.assertEqual(paid.univerin_revenue - old.univerin_revenue, old.customer_delivery_fee)   # the fee stays with UNIVERIN

    def test_model_a_too(self):
        b = self.bill(mov=D('350'), pricing_model=MODEL_A, rider_food_share_only=True)
        a = self.bill(mov=D('350'), pricing_model=MODEL_A)
        self.assertEqual(b.partner_compensation, a.partner_compensation - a.customer_delivery_fee)
        self.assertEqual(b.customer_total, a.customer_total)

    def test_off_keeps_the_old_pay(self):
        self.assertEqual(self.bill(mov=D('350')).partner_compensation, D('60.00'))    # 20 + 40 band fee at 5 km

    def test_switch_and_extras(self):
        IncentiveRule.objects.create(kind='peak', name='Lunch', amount=D('10'), is_active=True,
                                     start_time=time(0, 0), end_time=time(23, 59))
        u = User.objects.create(full_name='R', phone_number='9000044444', user_type='delivery_partner', town='Rajampet')
        with override_settings(RIDER_PAY_FOOD_SHARE_ONLY=True, MONTHLY_REWARDS_ENABLED=True):
            self.assertTrue(rules_from_config(None).rider_food_share_only)
            self.assertEqual(incentives_for('Rajampet'), [])
            self.assertEqual(session_bonus.run_daily(), [])
            self.assertIsNone(session_bonus.progress(u))
            self.assertFalse(monthly.on())
            self.assertEqual(monthly.run_daily(), [])
        with override_settings(RIDER_PAY_FOOD_SHARE_ONLY=False):
            self.assertFalse(rules_from_config(None).rider_food_share_only)
            self.assertEqual(len(incentives_for('Rajampet')), 1)
