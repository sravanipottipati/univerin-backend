"""Business Simulator, part 1."""
from decimal import Decimal as D

from django.test import TestCase, override_settings

from billing.engine import MODEL_A, MODEL_B
from offers.models import UniverinOffer
from orders.models import Order

from .models import AuditLog, SimulatorAssumptions
from .simulator import DEFAULTS, average, break_even, order, report, town
from .test_dashboard import API, signed_in


def amounts(o):
    return {r['label']: D(r['amount']) for r in o['rows']}


@override_settings(DEBUG=False)
class SimulatorTests(TestCase):
    def test_founders_model_a_example(self):
        o = amounts(order({**DEFAULTS, 'food_value': '180', 'gateway_rate': '0', 'refund_rate': '0'}, MODEL_A, D('1.5')))
        self.assertEqual((o['Food the buyer sees'], o['UNIVERIN margin left after rider share'], o['To the rider']), (D('225'), D('27'), D('38')))
        self.assertEqual(o['To the restaurant'], D('180'))

    def test_gst_and_pass_through_are_not_income(self):
        for model in (MODEL_A, MODEL_B):
            o = order({**DEFAULTS, 'gateway_rate': '0', 'refund_rate': '0'}, model, D('3'))
            rows = amounts(o)
            money_in = rows['Buyer pays']
            out = rows['To the restaurant'] + rows['To the rider'] + rows['GST to the government'] + rows['UNIVERIN keeps (contribution)']
            self.assertEqual(money_in, out, model)                         # every rupee is counted once
            self.assertNotIn('GST', ' '.join(r['label'] for r in o['rows'] if r['group'] == 'income'))

    def test_discount_and_rider_incentive_lower_only_univerin(self):
        base = order(DEFAULTS, MODEL_A, D('1.5'))
        more = order({**DEFAULTS, 'buyer_discount': '20', 'rider_extra': '10'}, MODEL_A, D('1.5'))
        self.assertEqual(more['restaurant_gets'], base['restaurant_gets'])
        self.assertEqual(more['rider_gets'] - base['rider_gets'], D('10'))
        self.assertLess(base['contribution'] - more['contribution'], D('31'))        # ₹30 plus a lower gateway charge
        self.assertGreater(base['contribution'] - more['contribution'], D('29'))

    def test_town_and_break_even(self):
        avg = average(DEFAULTS)
        n = break_even(DEFAULTS, avg)
        self.assertGreater(D(town(DEFAULTS, avg, n)['profit_month']), 0)
        self.assertLess(D(town(DEFAULTS, avg, n - 1)['profit_month']), 0)
        self.assertIsNone(break_even({**DEFAULTS, 'buyer_discount': '200'}, average({**DEFAULTS, 'buyer_discount': '200'})))
        r = report(DEFAULTS)
        self.assertEqual([q['orders_per_day'] for q in r['quick']], [20, 30, 50, 75, 100, 150, 200])

    def test_only_super_admin_and_nothing_real_changes(self):
        boss = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        self.assertTrue(boss.get(API + 'simulator/').data['simulation_only'])
        r = boss.post(API + 'simulator/', {'values': {'buyer_discount': '20'}}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(boss.post(API + 'simulator/', {'values': {'km_0_2': '90'}}, format='json', **h).status_code, 400)
        self.assertEqual(boss.post(API + 'simulator/settings/', {'values': {'marketing': '8000'}, 'confirmed': ['marketing']}, format='json', **h).status_code, 400)
        r = boss.post(API + 'simulator/settings/', {'values': {'marketing': '8000'}, 'confirmed': ['marketing', 'x'], 'reason': 'Founder said'}, format='json', **h)
        self.assertEqual((r.data['assumptions']['values']['marketing'], r.data['assumptions']['confirmed']), ('8000', ['marketing']))
        self.assertEqual((SimulatorAssumptions.objects.count(), AuditLog.objects.filter(action='simulator_settings_changed').count()), (1, 1))
        self.assertEqual((Order.objects.count(), UniverinOffer.objects.count()), (0, 0))
        staff = signed_in('finance_admin', scope_all=True, email='f@univerin.in')
        self.assertEqual(staff.get(API + 'simulator/').status_code, 403)
