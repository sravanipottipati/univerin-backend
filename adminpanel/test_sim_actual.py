"""Business Simulator, part 3: real numbers, approval and forecast against actual."""
from datetime import timedelta
from decimal import Decimal as D

from django.db import models
from django.test import TestCase, override_settings
from django.utils import timezone

from billing.models import OrderPricingBreakdown
from offers.models import UniverinOffer, UniverinOfferUse
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog, SimulatorScenario, Town
from .test_dashboard import API, signed_in


def blank():
    given = {'distance_km', 'food_value', 'customer_total', 'univerin_revenue', 'univerin_discount', 'restaurant_settlement', 'partner_compensation'}
    return {f.name: D('0') for f in OrderPricingBreakdown._meta.fields
            if isinstance(f, models.DecimalField) and f.name not in given and not f.has_default()}


@override_settings(DEBUG=False)
class SimActualTests(TestCase):
    def setUp(self):
        Town.objects.create(name='Rajampet')
        self.buyer = User.objects.create(full_name='B', phone_number='9000000901', user_type='buyer')
        owner = User.objects.create(full_name='S', phone_number='9000000902', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Rajampet')
        self.boss = signed_in('super_admin', scope_all=True)
        self.boss.credentials(HTTP_X_ADMIN_CSRF=self.boss.get(API + 'auth/me/').data['csrf'])

    def deliver(self, days_ago=0, discount='0', revenue='55', old=False):
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('400'), delivery_address='x', status='delivered')
        Order.objects.filter(pk=o.pk).update(delivered_at=timezone.now() - timedelta(days=days_ago))
        if not old:
            OrderPricingBreakdown.objects.create(order=o, rules_version='t', engine_version='2', pricing_model='A', distance_km=D('1'),
                                                 food_value=D('375'), customer_total=D('400'), univerin_revenue=D(revenue) - D(discount),
                                                 univerin_discount=D(discount), restaurant_settlement=D('300'), partner_compensation=D('30'),
                                                 **blank())
        return o

    def test_overview_reads_real_orders_and_never_counts_gst_or_pass_through(self):
        for _ in range(3):
            self.deliver()
        self.deliver(old=True)
        self.deliver(days_ago=40)
        a = self.boss.get(API + 'simulator/overview/?town=rajampet').data['actual']
        self.assertEqual((a['orders'], a['old_billing_orders'], a['days']), (3, 1, 30))
        self.assertEqual((D(a['income']), D(a['to_restaurants']), D(a['to_riders'])), (D('165'), D('900'), D('90')))
        gateway = D('1200') * D('0.02') * D('1.18')
        self.assertEqual(D(a['contribution']), D('165') - gateway)
        self.assertEqual(self.boss.get(API + 'simulator/overview/?town=Kodur').data['actual']['orders'], 0)

    def scenario(self, **campaign):
        c = {'days': '30', 'discount_type': 'flat', 'discount_value': '20', 'max_discount': '', 'min_order': '0', 'funded_by': 'univerin',
             'univerin_share': '50', 'redemption': '60', 'free_delivery': False, 'rider_extra': '0', 'reward': '0', 'budget': '',
             'baseline_per_day': '', 'uplift_low': '0', 'uplift_expected': '10', 'uplift_high': '20', **campaign}
        r = self.boss.post(API + 'simulator/scenarios/', {'name': '₹20 off', 'kind': 'offer', 'campaign': c}, format='json')
        return r.data['scenario']['id']

    def act(self, sid, action, **body):
        return self.boss.post(API + f'simulator/scenarios/{sid}/{action}/', body, format='json')

    def test_approval_starts_nothing_and_hand_off_waits_for_approval(self):
        sid = self.scenario()
        self.assertEqual(self.act(sid, 'approve').status_code, 409)              # submit first
        self.assertEqual(self.act(sid, 'send-to-offers', code='RJP20', town='Rajampet').status_code, 400)
        self.act(sid, 'submit')
        self.assertEqual(self.act(sid, 'reject').status_code, 400)
        self.assertEqual(self.act(sid, 'approve').data['scenario']['status'], 'approved')
        self.assertEqual(UniverinOffer.objects.count(), 0)                        # approving starts nothing
        r = self.act(sid, 'send-to-offers', code='RJP20', town='Rajampet')
        self.assertEqual((r.status_code, r.data['offer']['status']), (200, 'pending'), r.data)
        o = UniverinOffer.objects.get()
        self.assertEqual((o.towns, o.model_a_only, o.proposed, o.discount_value), (['Rajampet'], True, True, D('20')))
        self.assertEqual(self.act(sid, 'send-to-offers', code='RJP21', town='Rajampet').status_code, 400)       # only once
        self.assertEqual(AuditLog.objects.filter(action__startswith='simulation_').count(), 4)

    def test_only_univerin_paid_discounts_can_be_sent(self):
        sid = self.scenario(funded_by='restaurant')
        self.act(sid, 'submit'); self.act(sid, 'approve')
        self.assertIn('fully by UNIVERIN', self.act(sid, 'send-to-offers', code='RJP20', town='Rajampet').data['error'])

    def test_forecast_against_actual(self):
        sid = self.scenario()
        self.act(sid, 'submit'); self.act(sid, 'approve')
        self.act(sid, 'send-to-offers', code='RJP20', town='Rajampet',
                 starts_on=str(timezone.localdate() - timedelta(days=9)))
        url = API + f'simulator/scenarios/{sid}/actual/'
        self.assertEqual(self.boss.get(url).data['state'], 'not_started')       # still waiting for approval
        o = UniverinOffer.objects.get()
        o.status = 'active'; o.save()
        for d in range(10):
            self.deliver(days_ago=d + 10)                                          # before: 10 orders
        for d in range(40):
            order = self.deliver(days_ago=d % 9, discount='20')
            UniverinOfferUse.objects.create(offer=o, order=order, buyer=self.buyer, food_value=D('375'), discount=D('20'))
        r = self.boss.get(url).data
        self.assertEqual((r['state'], r['days'], r['uses'], r['order_growth']), ('running', 10, 40, '30'))
        rows = {x['key']: x for x in r['rows']}
        self.assertEqual((D(rows['orders']['actual']), D(rows['cost']['actual'])), (D('40'), D('800')))
        self.assertEqual(r['cost_per_extra_order'], '26.67')
        self.assertIn(r['result'], ('more_profit', 'loss', 'break_even'))
        self.assertEqual(SimulatorScenario.objects.get().offer, o)

    def test_only_the_super_admin(self):
        staff = signed_in('finance_admin', scope_all=True, email='f@univerin.in')
        self.assertEqual(staff.get(API + 'simulator/overview/').status_code, 403)
