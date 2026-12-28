"""Founder's deposit code (28 Dec 2026): no deposit for a month, then 5 parts; a missed part stops new orders."""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.test_alerts_reports import csrf
from adminpanel.test_dashboard import API, signed_in
from delivery_partner.models import DeliveryPartner
from users.models import User

from .models import DepositAccount, DepositCoupon, DepositTransaction
from .rules import account_for, add_cash, amount_due, apply_coupon, can_take_orders, plan_next, status_of


@override_settings(DEPOSIT_ENABLED=True, RIDER_REFERRAL_ENABLED=True, DEBUG=False)
class FounderCodeTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.code = DepositCoupon.objects.create(code='RIDER2027', starts_at=self.now - timedelta(days=1), ends_at=self.now + timedelta(days=5),
                                                 free_days=30, parts=5, every_days=7)
        self.rider = User.objects.create(full_name='Kiran', phone_number='9000003001', user_type='delivery_partner', town='Rajampet')
        DeliveryPartner.objects.create(user=self.rider, status='approved')

    def pay(self, acc, amount, n):
        add_cash(DepositAccount.objects.select_for_update().get(pk=acc.pk), DepositTransaction.COLLECTION, amount, payment_id=f'pay_{n}')
        return DepositAccount.objects.get(pk=acc.pk)

    def test_free_month_then_parts(self):
        self.assertFalse(can_take_orders(self.rider))                                   # deposit on: must pay
        acc = apply_coupon(self.rider, 'rider2027')
        self.assertTrue(can_take_orders(self.rider))                                    # free month
        self.assertEqual(status_of(acc), 'plan')
        later = acc.plan_starts_at + timedelta(hours=1)                                 # first part now due
        self.assertEqual(status_of(acc, now=later), 'plan_due')
        with patch('deposits.rules.timezone.now', return_value=later):
            self.assertFalse(can_take_orders(self.rider))
            self.assertEqual(amount_due(acc), D('200.00'))
            acc = self.pay(acc, '200', 1)
            self.assertTrue(can_take_orders(self.rider))
        week3 = acc.plan_starts_at + timedelta(days=14, hours=1)                         # parts 2 and 3 due
        with patch('deposits.rules.timezone.now', return_value=week3):
            self.assertEqual(amount_due(acc), D('400.00'))
            acc = self.pay(acc, '400', 2)
            self.assertEqual(status_of(acc), 'plan')
        self.assertEqual(plan_next(acc)[1], D('200.00'))
        acc = self.pay(acc, '400', 3)
        self.assertEqual(status_of(acc), 'paid')
        self.assertEqual(acc.balance, D('1000.00'))
        self.assertTrue(acc.ledger_matches())

    def test_window_once_and_already_paid(self):
        DepositCoupon.objects.filter(pk=self.code.pk).update(ends_at=self.now - timedelta(minutes=1))
        with self.assertRaises(ValueError):
            apply_coupon(self.rider, 'RIDER2027')
        DepositCoupon.objects.filter(pk=self.code.pk).update(ends_at=self.now + timedelta(days=1))
        apply_coupon(self.rider, 'RIDER2027')
        with self.assertRaises(ValueError):
            apply_coupon(self.rider, 'RIDER2027')                                       # once
        other = User.objects.create(full_name='P', phone_number='9000003002', user_type='delivery_partner')
        acc = account_for(other)
        self.pay(acc, '1000', 9)
        with self.assertRaises(ValueError):
            apply_coupon(other, 'RIDER2027')

    def test_typed_in_the_referral_box_and_deposit_screen(self):
        c = APIClient(); c.force_authenticate(self.rider)
        r = c.post('/api/dp/referral/apply/', {'code': 'RIDER2027'}, format='json')
        self.assertEqual((r.status_code, r.data.get('deposit_plan')), (200, True), r.data)
        d = c.get('/api/dp/deposit/').data
        self.assertTrue(d['can_take_orders'])
        self.assertEqual((d['plan']['parts'], d['plan']['part'], d['plan']['free_now']), (5, '200.00', True))

    def test_super_admin_makes_codes(self):
        admin = signed_in('super_admin', scope_all=True)
        body = {'code': 'sankranti', 'starts_at': self.now.isoformat(), 'ends_at': (self.now + timedelta(days=3)).isoformat(),
                'free_days': 30, 'parts': 5, 'every_days': 7}
        r = admin.post(API + 'deposits/codes/', body, format='json', HTTP_X_ADMIN_CSRF=csrf(admin))
        self.assertEqual((r.status_code, r.data['code']['code']), (200, 'SANKRANTI'), r.data)
        self.assertEqual(admin.post(API + 'deposits/codes/', body, format='json', HTTP_X_ADMIN_CSRF=csrf(admin)).status_code, 400)
        town = signed_in('town_admin', towns=['Rajampet'], email='t3@univerin.in')
        self.assertEqual(town.post(API + 'deposits/codes/', dict(body, code='X1234'), format='json', HTTP_X_ADMIN_CSRF=csrf(town)).status_code, 403)
        self.assertEqual(len(town.get(API + 'deposits/codes/').data['codes']), 2)
