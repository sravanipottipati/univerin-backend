"""Business Simulator, part 2: campaigns and saved scenarios."""
from decimal import Decimal

from django.test import TestCase, override_settings

from offers.models import UniverinOffer
from orders.models import Order

from .sim_campaign import clean_campaign, simulate
from .simulator import DEFAULTS
from .test_dashboard import API, signed_in

FLAT = {'uplift_low': '0', 'uplift_expected': '0', 'uplift_high': '0'}


def run(**kw):
    c, error = clean_campaign({'baseline_per_day': '50', **kw})
    assert not error, error
    return simulate(dict(DEFAULTS), c)


def row(r, case):
    return next(x for x in r['rows'] if x['case'] == case)


@override_settings(DEBUG=False)
class CampaignTests(TestCase):
    def test_no_change_is_the_same_as_no_campaign(self):
        r = run(**FLAT)
        self.assertEqual(row(r, 'expected')['profit'], row(r, 'none')['profit'])
        self.assertEqual(r['break_even_uplift'], '0.0')

    def test_20_and_50_discounts(self):
        r20, r30, r50 = (run(discount_value=d, redemption='100') for d in ('20', '30', '50'))
        self.assertGreater(Decimal(r30['break_even_uplift']), Decimal(r20['break_even_uplift']))
        self.assertIsNone(r50['break_even_uplift'])                               # ₹50 off on every order: each order loses money
        e = row(r20, 'expected')
        self.assertEqual(Decimal(e['promo']), Decimal('20') * Decimal(e['orders']))
        # At the break-even uplift the campaign earns what no campaign earns (within rounding).
        u = r20['break_even_uplift']
        r = run(discount_value='20', redemption='100', uplift_low=u, uplift_expected=u, uplift_high=u)
        self.assertLess(abs(Decimal(row(r, 'expected')['contribution']) - Decimal(row(r, 'none')['contribution'])), Decimal('100'))
        self.assertTrue(any('No number' in w for w in r50['warnings']))
        self.assertTrue(any('break even' in w for w in r30['warnings']))

    def test_rider_incentive_and_a_mix(self):
        e = row(run(rider_extra='10', **FLAT), 'expected')
        self.assertEqual(Decimal(e['rider_extra']), Decimal('15000.00'))          # ₹10 × 1,500 orders
        both = row(run(rider_extra='10', discount_value='20', redemption='100', **FLAT), 'expected')
        self.assertLess(Decimal(both['contribution']), Decimal(e['contribution']))

    def test_restaurant_paid_discount_costs_univerin_nothing(self):
        ours = row(run(discount_value='20', redemption='100'), 'expected')
        theirs = row(run(discount_value='20', redemption='100', funded_by='restaurant'), 'expected')
        self.assertEqual(Decimal(theirs['promo']), 0)
        self.assertGreater(Decimal(theirs['contribution']), Decimal(ours['contribution']))

    def test_percent_minimum_and_free_delivery(self):
        small = row(run(discount_type='percent', discount_value='10', max_discount='30', min_order='1000', redemption='100', **FLAT), 'expected')
        self.assertEqual(Decimal(small['promo']), 0)                                # food below the minimum
        capped = row(run(discount_type='percent', discount_value='50', max_discount='30', redemption='100', **FLAT), 'expected')
        self.assertEqual(Decimal(capped['promo']), Decimal('30') * Decimal(capped['orders']))
        free = run(free_delivery=True, redemption='100', **FLAT)                     # ₹375 food is already free delivery
        self.assertEqual(row(free, 'expected')['profit'], row(free, 'none')['profit'])

    def test_budget_rewards_and_most_discount(self):
        r = run(discount_value='20', redemption='100', budget='1000', reward='20')
        self.assertTrue(any('budget' in w for w in r['warnings']))
        self.assertTrue(any('15%' in w for w in r['warnings']))
        most = Decimal(run(discount_value='10')['max_discount'])
        self.assertGreater(most, 0)
        at = row(run(discount_value=str(most), redemption='60'), 'expected')
        over = row(run(discount_value=str(most + 1), redemption='60'), 'expected')
        none = row(run(), 'none')
        self.assertGreaterEqual(Decimal(at['contribution']), Decimal(none['contribution']))
        self.assertLess(Decimal(over['contribution']), Decimal(none['contribution']))

    def test_bad_input(self):
        for bad in ({'discount_type': 'x'}, {'funded_by': 'x'}, {'redemption': '150'}, {'uplift_low': '30', 'uplift_expected': '10'},
                    {'discount_type': 'percent', 'discount_value': '120'}, {'days': 'abc'}):
            self.assertIsNotNone(clean_campaign(bad)[1], bad)

    def test_save_compare_and_old_settings_kept(self):
        boss = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        self.assertEqual(boss.post(API + 'simulator/campaign/', {'campaign': {'discount_type': 'x'}}, format='json', **h).status_code, 400)
        self.assertEqual(boss.post(API + 'simulator/campaign/', {'campaign': {'discount_value': '20'}}, format='json', **h).status_code, 200)
        self.assertEqual(boss.post(API + 'simulator/scenarios/', {'name': 'x'}, format='json', **h).status_code, 400)
        s = boss.post(API + 'simulator/scenarios/', {'name': '₹20 off', 'kind': 'offer', 'campaign': {'discount_value': '20'}},
                      format='json', **h).data['scenario']
        boss.post(API + 'simulator/settings/', {'values': {'food_value': '500'}, 'reason': 'New average'}, format='json', **h)
        again = boss.get(API + f"simulator/scenarios/?ids={s['id']}").data['scenarios'][0]
        self.assertEqual((again['values']['food_value'], again['kind_label']), ('300', 'Offer'))
        self.assertEqual(len(boss.get(API + 'simulator/scenarios/').data['scenarios']), 1)
        self.assertEqual((Order.objects.count(), UniverinOffer.objects.count()), (0, 0))
        staff = signed_in('finance_admin', scope_all=True, email='f@univerin.in')
        hs = {'HTTP_X_ADMIN_CSRF': staff.get(API + 'auth/me/').data['csrf']}
        self.assertEqual(staff.post(API + 'simulator/campaign/', {}, format='json', **hs).status_code, 403)
