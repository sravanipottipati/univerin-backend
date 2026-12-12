from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone

from billing.incentives import incentives_for, record_delivery_earning, rule_applies
from billing.models import IncentiveRule, PartnerEarning
from delivery_partner.models import DeliveryPartner
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog, Town
from .test_dashboard import API, signed_in

IST = ZoneInfo('Asia/Kolkata')


def at(day, hh, mm=0):  # 2026-12-14 is a Monday
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


class RuleTests(TestCase):
    def test_hours_days_and_range(self):
        peak = IncentiveRule(kind='peak', name='Lunch', amount=Decimal('10'), start_time=time(12), end_time=time(14))
        self.assertTrue(rule_applies(peak, 'Kodur', at(14, 12, 30)))
        self.assertFalse(rule_applies(peak, 'Kodur', at(14, 14, 0)))
        night = IncentiveRule(kind='peak', name='Late', amount=Decimal('5'), start_time=time(22), end_time=time(1))
        self.assertTrue(rule_applies(night, 'Kodur', at(14, 23)))
        self.assertTrue(rule_applies(night, 'Kodur', at(15, 0, 30)))
        self.assertFalse(rule_applies(night, 'Kodur', at(15, 2)))
        weekend = IncentiveRule(kind='other', name='Weekend', amount=Decimal('5'), days=[5, 6])
        self.assertFalse(rule_applies(weekend, 'Kodur', at(14, 12)))  # Monday
        self.assertTrue(rule_applies(weekend, 'Kodur', at(19, 12)))   # Saturday
        rain = IncentiveRule(kind='rain', name='Rain', amount=Decimal('15'), town='Kodur',
                             starts_at=at(14, 10), ends_at=at(14, 13))
        self.assertTrue(rule_applies(rain, 'kodur', at(14, 11)))
        self.assertFalse(rule_applies(rain, 'Rajampet', at(14, 11)))
        self.assertFalse(rule_applies(rain, 'Kodur', at(14, 13)))

    def test_town_rule_beats_central_and_kinds_add_up(self):
        IncentiveRule.objects.create(kind='peak', name='All towns', amount=Decimal('20'))
        IncentiveRule.objects.create(kind='peak', name='Kodur peak', town='Kodur', amount=Decimal('8'))
        IncentiveRule.objects.create(kind='rain', name='Rain', amount=Decimal('15'))
        IncentiveRule.objects.create(kind='rain', name='Off', amount=Decimal('99'), is_active=False)
        got = {d['kind']: (d['name'], d['amount']) for d in incentives_for('Kodur')}
        self.assertEqual(got, {'peak': ('Kodur peak', '8.00'), 'rain': ('Rain', '15.00')})
        got = {d['kind']: d['name'] for d in incentives_for('Rajampet')}
        self.assertEqual(got['peak'], 'All towns')


class EarningTests(TestCase):
    def setUp(self):
        buyer = User.objects.create(full_name='B', phone_number='9960000001', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9960000002', user_type='vendor')
        self.dp_user = User.objects.create(full_name='Ravi', phone_number='9960000003', user_type='delivery_partner', town='Kodur')
        self.dp = DeliveryPartner.objects.create(user=self.dp_user, status='approved')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        self.order = Order.objects.create(buyer=buyer, vendor=shop, total_amount=Decimal('300'), status='delivered',
                                          dp_status='delivered', delivery_address='x', payment_mode='cod',
                                          delivery_fee=Decimal('25'), delivery_partner=self.dp_user)

    def test_saved_once_with_incentive(self):
        IncentiveRule.objects.create(kind='rain', name='Rain', town='Kodur', amount=Decimal('15'))
        e = record_delivery_earning(self.order.id)
        self.assertEqual((e.base_pay, e.incentive, e.total), (Decimal('25.00'), Decimal('15.00'), Decimal('40.00')))
        IncentiveRule.objects.create(kind='peak', name='Peak', amount=Decimal('10'))
        self.assertEqual(record_delivery_earning(self.order.id).total, Decimal('40.00'))  # not recalculated
        self.assertEqual(PartnerEarning.objects.count(), 1)

    @override_settings(DEBUG=False)
    def test_admin_rules_and_statement(self):
        Town.objects.create(name='Kodur')
        boss = signed_in('super_admin', scope_all=True, email='b@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': boss.get(API + 'auth/me/').data['csrf']}
        r = boss.post(API + 'incentives/', {'kind': 'rain', 'town': 'kodur', 'amount': '15', 'hours': 3}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['rule']['live_now'])
        self.assertEqual(r.data['rule']['town'], 'Kodur')
        self.assertEqual(boss.post(API + 'incentives/', {'kind': 'peak', 'amount': '0'}, format='json', **h).status_code, 400)
        record_delivery_earning(self.order.id)
        st = boss.get(API + f'partners/{self.dp.id}/earnings/').data
        self.assertEqual(st['totals'], {'base_pay': '25.00', 'incentive': '15.00', 'total': '40.00'})
        rid = r.data['rule']['id']
        self.assertFalse(boss.post(API + f'incentives/{rid}/stop/', format='json', **h).data['rule']['live_now'])
        self.assertTrue(AuditLog.objects.filter(action='incentive_created').exists())

        town = signed_in('town_admin', towns=['Kodur'], email='t@univerin.in')
        ht = {'HTTP_X_ADMIN_CSRF': town.get(API + 'auth/me/').data['csrf']}
        # A Town Admin sets incentives for their own town, not for all towns or other towns.
        self.assertEqual(town.post(API + 'incentives/', {'kind': 'peak', 'town': 'Kodur', 'amount': '5'}, format='json', **ht).status_code, 200)
        self.assertEqual(town.post(API + 'incentives/', {'kind': 'peak', 'amount': '5'}, format='json', **ht).status_code, 403)
        Town.objects.create(name='Rajampet')
        self.assertEqual(town.post(API + 'incentives/', {'kind': 'peak', 'town': 'Rajampet', 'amount': '5'}, format='json', **ht).status_code, 403)
        self.assertEqual(len(town.get(API + 'incentives/').data['rules']), 2)

    @override_settings(DEBUG=False)
    def test_central_rule_needs_super_admin(self):
        ops = signed_in('regional_admin', towns=['Kodur'], email='r@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': ops.get(API + 'auth/me/').data['csrf']}
        r = ops.post(API + 'incentives/', {'kind': 'peak', 'amount': '10', 'start_time': '12:00', 'end_time': '14:00'}, format='json', **h)
        self.assertEqual(r.status_code, 403)
