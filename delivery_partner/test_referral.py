"""Rider referral, founder's Rewards Guide (28 Dec 2026): Rs 200 at 20 deliveries + Rs 300 at 50, max Rs 500."""
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.test_alerts_reports import csrf
from adminpanel.test_dashboard import API, signed_in
from billing.models import PartnerReward
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import DeliveryPartner, RiderReferral
from .referral import check_reward


@override_settings(RIDER_REFERRAL_ENABLED=True, DEPOSIT_ENABLED=False, DEPOSIT_TEST_PHONES=(), DEBUG=False)
class ReferralTests(TestCase):
    def setUp(self):
        self.old = self.rider('9000001001', 'Old Ravi')
        self.new = self.rider('9000001002', 'New Kiran')
        u = User.objects.create(full_name='S', phone_number='9000001003', user_type='vendor')
        self.shop = Vendor.objects.create(user=u, shop_name='R', category='restaurant', phone_number='9', address='x', town='Rajampet', status='approved')
        self.buyer = User.objects.create(full_name='B', phone_number='9000001004', user_type='buyer')

    def rider(self, phone, name, status='approved'):
        u = User.objects.create(full_name=name, phone_number=phone, user_type='delivery_partner', town='Rajampet')
        DeliveryPartner.objects.create(user=u, status=status)
        return u

    def client_for(self, u):
        c = APIClient(); c.force_authenticate(u); return c

    def deliver(self, n):
        for _ in range(n):
            Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('100'), delivery_address='x',
                                 status='delivered', dp_status='delivered', delivery_partner=self.new)

    def test_code_steps_and_payment(self):
        code = self.client_for(self.old).get('/api/dp/referral/').data['code']
        r = self.client_for(self.new).post('/api/dp/referral/apply/', {'code': code.lower()}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.deliver(19)
        self.assertEqual(check_reward(self.new), 0)
        self.deliver(1)
        self.assertEqual(check_reward(self.new), D('200'))
        self.assertEqual(check_reward(self.new), 0)                        # never twice
        self.deliver(30)
        self.assertEqual(check_reward(self.new), D('300'))
        rewards = PartnerReward.objects.filter(partner=self.old, kind='referral', status='approved')
        self.assertEqual(sorted(x.amount for x in rewards), [D('200'), D('300')])
        self.assertEqual(RiderReferral.objects.get().status, 'done')
        d = self.client_for(self.old).get('/api/dp/referral/').data
        self.assertEqual((d['earned'], d['max'], d['riders'][0]['name']), ('500.00', '500.00', 'New'))

    def test_jump_pays_both_steps_and_not_approved_waits(self):
        RiderReferral.objects.create(referrer=self.old, referred=self.new, plan=[{'at': 20, 'amount': '200'}, {'at': 50, 'amount': '300'}])
        DeliveryPartner.objects.filter(user=self.new).update(status='pending_verification')
        self.deliver(55)
        self.assertEqual(check_reward(self.new), 0)
        DeliveryPartner.objects.filter(user=self.new).update(status='approved')
        self.assertEqual(check_reward(self.new), D('500'))

    def test_rules_against_misuse(self):
        mine = self.client_for(self.new)
        own = mine.get('/api/dp/referral/').data['code']
        self.assertEqual(mine.post('/api/dp/referral/apply/', {'code': own}, format='json').status_code, 400)
        self.assertEqual(mine.post('/api/dp/referral/apply/', {'code': 'ZZZZZZ'}, format='json').status_code, 400)
        code = self.client_for(self.old).get('/api/dp/referral/').data['code']
        self.deliver(1)                                                       # already delivering: too late
        self.assertEqual(mine.post('/api/dp/referral/apply/', {'code': code}, format='json').status_code, 400)
        late = self.rider('9000001009', 'Late')
        DeliveryPartner.objects.filter(user=late).update(created_at=timezone.now() - timedelta(days=20))
        self.assertEqual(self.client_for(late).post('/api/dp/referral/apply/', {'code': code}, format='json').status_code, 400)
        buyer = self.client_for(self.buyer)
        self.assertEqual(buyer.get('/api/dp/referral/').data, {'enabled': False})

    @override_settings(RIDER_REFERRAL_ENABLED=False, RIDER_REFERRAL_TEST_PHONES=())
    def test_switch_off(self):
        self.assertEqual(self.client_for(self.old).get('/api/dp/referral/').data, {'enabled': False})
        self.assertEqual(self.client_for(self.new).post('/api/dp/referral/apply/', {'code': 'X'}, format='json').status_code, 403)

    def test_daily_bonus_budget_ignores_referrals(self):
        from billing.session_bonus import committed
        PartnerReward.objects.create(event_id='referral:x', partner=self.old, kind='referral', town='Rajampet',
                                     day=timezone.localdate(), amount=D('200'), status='approved')
        self.assertEqual(committed('Rajampet', timezone.localdate()), 0)

    def test_admin_list_and_plan(self):
        RiderReferral.objects.create(referrer=self.old, referred=self.new, plan=[{'at': 20, 'amount': '200'}])
        admin = signed_in('super_admin', scope_all=True)
        d = admin.get(API + 'rider-referrals/').data
        self.assertEqual((d['rows'][0]['referred'], d['plan'][0]['amount']), ('New Kiran', '200.00'))
        bad = admin.post(API + 'rider-referrals/plan/', {'steps': [{'at': 20, 'amount': 300}, {'at': 50, 'amount': 300}]}, format='json', HTTP_X_ADMIN_CSRF=csrf(admin))
        self.assertEqual(bad.status_code, 400, bad.data)
        self.assertEqual(admin.post(API + 'rider-referrals/plan/', {'steps': [{'at': 10, 'amount': 100}, {'at': 40, 'amount': 400}]}, format='json', HTTP_X_ADMIN_CSRF=csrf(admin)).status_code, 200)
        self.assertEqual(self.client_for(self.old).get('/api/dp/referral/').data['plan'][0], {'at': 10, 'amount': '100.00'})
        town = signed_in('town_admin', towns=['Rajampet'], email='t2@univerin.in')
        self.assertEqual(town.post(API + 'rider-referrals/plan/', {'steps': [{'at': 5, 'amount': 50}]}, format='json', HTTP_X_ADMIN_CSRF=csrf(town)).status_code, 403)
