"""Daily bonus of delivery partners: milestones, budget, checks, payout (founder, 18 Dec 2026)."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.alerts import find_problems
from adminpanel.models import AuditLog, Town
from adminpanel.settlements import create_settlement
from adminpanel.test_dashboard import API, signed_in
from billing import session_bonus as sb
from billing.earnings import partner_balance
from billing.models import PartnerEarning, PartnerReward, TownBonus
from delivery_partner.models import DeliveryPartner
from orders.models import Order
from users.models import User
from vendors.models import Vendor

IST = ZoneInfo('Asia/Kolkata')


@override_settings(DEBUG=False)
class DailyBonusTests(TestCase):
    def setUp(self):
        cache.clear()
        self.n = 0
        self.today = timezone.localdate()
        self.day = self.today - timedelta(days=1)
        self.ravi, self.sita = self.partner('Ravi'), self.partner('Sita')
        self.buyers = [self.user('buyer') for _ in range(8)]
        self.shop = Vendor.objects.create(user=self.user('vendor'), shop_name='S', category='restaurant', phone_number='9', address='x',
                                          town='Kodur', status='approved')
        self.town = TownBonus.objects.create(town='Kodur', runs_from=self.today - timedelta(days=60))
        Town.objects.get_or_create(name='Kodur')

    def user(self, kind, name=None, town=None):
        self.n += 1
        return User.objects.create(full_name=name or f'{kind}{self.n}', phone_number=f'97{self.n:08d}', user_type=kind, town=town)

    def partner(self, name):
        u = self.user('delivery_partner', name, 'Kodur')
        DeliveryPartner.objects.create(user=u, status='approved', payout_method='upi', upi_id='a@upi')
        return u

    def deliver(self, who, count, day=None, hour=12, buyers=None, **kw):
        for i in range(count):
            at = datetime.combine(day or self.day, datetime.min.time(), IST).replace(hour=hour, minute=i)
            o = Order.objects.create(**{**dict(buyer=(buyers or self.buyers)[i % len(buyers or self.buyers)], vendor=self.shop, total_amount=D('200'),
                                               delivery_fee=D('20'), status='delivered', dp_status='delivered', delivery_address='x', payment_mode='online',
                                               payment_status='paid', delivery_partner=who), **kw})
            Order.objects.filter(pk=o.pk).update(delivered_at=at)
            PartnerEarning.objects.create(order=o, partner=who, town='Kodur', base_pay=D('20'), total=D('20'), delivered_at=at)

    def close(self):
        return sb.close_day(self.town, self.day)

    # ── the milestones ────────────────────────────────────────────────────
    def test_founders_examples_only_the_highest_is_paid(self):
        got = {n: (sb.reached(sb.DEFAULT_TIERS, n) or {}).get('amount') for n in (0, 4, 5, 7, 8, 9, 10, 14, 15, 17, 18, 19, 20, 55)}
        self.assertEqual(got, {0: None, 4: None, 5: '30', 7: '30', 8: '75', 9: '75', 10: '125', 14: '125', 15: '200', 17: '200',
                               18: '250', 19: '250', 20: '300', 55: '300'})

    def test_one_reward_a_day_and_never_twice(self):
        self.deliver(self.ravi, 8); self.deliver(self.sita, 4)
        self.assertEqual([(r.partner_id, r.amount, r.status) for r in self.close()], [(self.ravi.pk, D('75'), 'approved')])
        self.assertEqual(self.close(), [])
        self.assertEqual(PartnerReward.objects.count(), 1)

    def test_day_is_midnight_to_midnight_in_india(self):
        self.deliver(self.ravi, 4)
        self.deliver(self.ravi, 1, hour=23)                                    # still the same day
        self.deliver(self.ravi, 3, day=self.today, hour=0)                     # the next day
        self.assertEqual(self.close()[0].deliveries, 5)

    def test_not_genuine_deliveries_do_not_count(self):
        self.deliver(self.ravi, 4)
        self.deliver(self.ravi, 1, buyers=[self.ravi])                         # his own order
        self.deliver(self.ravi, 1, status='cancelled')
        self.assertEqual(self.close(), [])

    def test_many_orders_of_one_customer_wait_for_a_check(self):
        self.deliver(self.ravi, 5, buyers=self.buyers[:1]); self.deliver(self.sita, 6, buyers=self.buyers[:2])
        self.assertEqual({r.partner_id: (r.status, r.reason_code) for r in self.close()},
                         {self.ravi.pk: ('held', 'same_customer'), self.sita.pk: ('approved', '')})
        self.assertTrue(any(k.startswith('rewards_waiting') for k in find_problems()))

    def test_budget_first_to_reach_gets_it_the_rest_wait(self):
        TownBonus.objects.update(monthly_budget=D('100')); self.town.refresh_from_db()
        self.deliver(self.ravi, 8, hour=15); self.deliver(self.sita, 8, hour=10)
        self.assertEqual([(r.partner_id, r.status, r.reason_code) for r in self.close()],
                         [(self.sita.pk, 'approved', ''), (self.ravi.pk, 'held', 'budget')])

    def test_town_off_means_no_bonus(self):
        self.deliver(self.ravi, 8)
        for change in ({'runs_from': None}, {'runs_from': self.today, 'runs_until': None}, {'runs_from': self.day - timedelta(days=9), 'runs_until': self.day - timedelta(days=1)}):
            TownBonus.objects.update(**change); self.town.refresh_from_db()
            self.assertEqual(self.close(), [])

    # ── the nightly run ───────────────────────────────────────────────────
    def test_nightly_run_once_and_catches_up(self):
        at = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=IST)
        self.deliver(self.ravi, 8)
        self.assertEqual(sb.run_daily(at(self.today, 0, 5)), [])               # too early
        self.assertEqual(len(sb.run_daily(at(self.today, 0, 20))), 1)
        self.assertEqual(sb.run_daily(at(self.today, 9, 0)), [])
        self.deliver(self.ravi, 5, day=self.today); self.deliver(self.ravi, 10, day=self.today + timedelta(days=1))
        self.assertEqual([r.amount for r in sb.run_daily(at(self.today + timedelta(days=2), 7, 0))], [D('30'), D('125')])   # worker was down

    # ── the money ─────────────────────────────────────────────────────────
    def test_paid_once_through_the_settlement(self):
        self.deliver(self.ravi, 8); self.close()
        self.assertEqual(partner_balance(self.ravi)['balance'], '235.00')      # 8 × 20 + 75
        s = create_settlement('partner', self.day, self.day, None, 'T')
        line = s.lines.get()
        self.assertEqual((line.amount, line.detail['daily_bonus'], line.detail['delivery_pay']), (D('235'), '75.00', '160.00'))
        self.assertIsNone(create_settlement('partner', self.day, self.day, None, 'T'))      # nothing twice
        c = signed_in('super_admin', scope_all=True); h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        self.assertEqual(c.post(f'{API}settlements/{s.id}/cancel/', **h).status_code, 200)  # cancelled: the reward is free again
        again = create_settlement('partner', self.day, self.day, None, 'T').lines.get()
        self.assertEqual(again.amount, D('235'))
        again.status = 'paid'; again.save()
        self.assertEqual(partner_balance(self.ravi)['balance'], '0.00')
        self.assertEqual(sb.recent(self.ravi)[0]['state'], 'paid')

    def test_held_or_rejected_is_never_paid(self):
        self.deliver(self.ravi, 5, buyers=self.buyers[:1]); self.close()
        self.assertEqual(create_settlement('partner', self.day, self.day, None, 'T').lines.get().amount, D('100'))
        PartnerReward.objects.update(status='approved')                        # approved later: paid alone next time
        self.assertEqual(create_settlement('partner', self.day, self.day, None, 'T').lines.get().amount, D('30'))

    # ── the partner's app ─────────────────────────────────────────────────
    def test_app_progress(self):
        self.deliver(self.ravi, 6, day=self.today, hour=0)
        c = APIClient(); c.force_authenticate(self.ravi)
        d = c.get('/api/dp/assistant/').data
        self.assertEqual((d['bonus']['done'], d['bonus']['amount'], d['bonus']['next']), (6, '30', {'at': 8, 'amount': '75', 'left': 2}))
        self.assertFalse(d['bonus']['budget_over']); self.assertEqual(d['sos_numbers'], ['7095124427', '9000869619'])
        TownBonus.objects.all().delete()
        self.assertIsNone(c.get('/api/dp/assistant/').data['bonus'])

    # ── the admin pages ───────────────────────────────────────────────────
    def admin(self, role='super_admin', **kw):
        c = signed_in(role, email=f'{role}@univerin.in', **(kw or {'scope_all': True}))
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        return lambda path, body=None: (c.get(API + path) if body is None else c.post(API + path, body, format='json', **h))

    def test_super_admin_changes_amounts_from_tomorrow(self):
        call = self.admin()
        new = [{'min': 4, 'amount': '20'}, {'min': 9, 'amount': '90.50'}]
        self.assertEqual(call('bonuses/plan/', {'tiers': new}).status_code, 400)                # no reason
        for bad in ([], [{'min': 5, 'amount': 'x'}], [{'min': 5, 'amount': '30'}, {'min': 5, 'amount': '40'}], [{'min': 5, 'amount': '30'}, {'min': 8, 'amount': '20'}],
                    [{'min': 0, 'amount': '30'}], [{'min': 5, 'amount': 'NaN'}], 'x'):
            self.assertEqual(call('bonuses/plan/', {'tiers': bad, 'reason': 'New prices'}).status_code, 400, bad)
        self.assertEqual(call('bonuses/plan/', {'tiers': new, 'reason': 'New prices'}).status_code, 200)
        self.assertEqual(sb.tiers_for(self.today), sb.DEFAULT_TIERS)
        self.assertEqual(sb.tiers_for(self.today + timedelta(days=1)), [{'min': 4, 'amount': '20'}, {'min': 9, 'amount': '90.5'}])
        self.assertEqual(call('bonuses/').data['next_plan']['tiers'][0]['min'], 4)
        self.assertTrue(AuditLog.objects.filter(action='bonus_plan_changed', reason='New prices').exists())

    def test_town_admin_changes_only_his_budget(self):
        call = self.admin('town_admin', towns=['Kodur'])
        self.assertEqual(call('bonuses/plan/', {'tiers': sb.DEFAULT_TIERS, 'reason': 'New prices'}).status_code, 403)
        self.assertEqual(call('bonuses/town/', {'town': 'Kodur', 'on': False, 'reason': 'Stop it'}).status_code, 403)
        self.assertEqual(call('bonuses/town/', {'town': 'Kodur', 'budget': '12000', 'reason': 'Festival month'}).data['town']['budget'], '12000.00')
        Town.objects.get_or_create(name='Nellore')
        self.assertEqual(call('bonuses/town/', {'town': 'Nellore', 'budget': '5', 'reason': 'Festival month'}).status_code, 404)
        for bad in ('-1', 'abc', '99999999', 'NaN'):
            self.assertEqual(call('bonuses/town/', {'town': 'Kodur', 'budget': bad, 'reason': 'Festival month'}).status_code, 400, bad)
        self.assertEqual([t['town'] for t in call('bonuses/').data['towns']], ['Kodur'])

    def test_switching_a_town_on_and_off(self):
        TownBonus.objects.all().delete()
        call, body = self.admin(), {'town': 'kodur', 'reason': 'Pilot town'}
        t = call('bonuses/town/', {**body, 'on': True}).data['town']
        self.assertEqual((t['on'], t['from'], t['budget']), (True, str(self.today + timedelta(days=1)), '10000.00'))     # full days only
        self.assertIsNone(call('bonuses/town/', {**body, 'on': False}).data['town']['from'])                             # before it began
        TownBonus.objects.update(runs_from=self.day, runs_until=None)
        self.assertEqual(call('bonuses/town/', {**body, 'on': False}).data['town']['until'], str(self.today))           # today was promised
        self.assertTrue(TownBonus.objects.get().runs_on(self.today))
        t = call('bonuses/town/', {**body, 'on': True}).data['town']
        self.assertEqual((t['on'], t['from']), (True, str(self.day)))

    def test_deciding_a_waiting_reward(self):
        TownBonus.objects.update(monthly_budget=D('50')); self.town.refresh_from_db()
        self.deliver(self.ravi, 8); r = self.close()[0]
        call = self.admin('town_admin', towns=['Kodur'])
        self.assertEqual(len(call('bonuses/').data['waiting']), 1)
        path = f'bonuses/rewards/{r.id}/'
        self.assertIn('Increase the monthly budget', call(path + 'approve/', {'reason': 'Checked'}).data['error'])
        call('bonuses/town/', {'town': 'Kodur', 'budget': '500', 'reason': 'More orders'})
        self.assertEqual(call(path + 'approve/', {'reason': 'Checked'}).data['reward']['state'], 'approved')
        self.assertEqual(call(path + 'reject/', {'reason': 'Changed mind'}).status_code, 409)
