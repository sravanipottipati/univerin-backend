from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from orders.models import Order, Refund
from users.models import User
from vendors.models import Vendor

from .models import AdminAccount, AdminRole
import time

from .security import encrypt_secret, new_totp_secret, totp_code

API = '/api/admin-panel/'
PASSWORD = 'Strong-pass-2026!'


def signed_in(role_key, scope_all=False, towns=(), email='a@univerin.in'):
    secret = new_totp_secret()
    acc = AdminAccount(email=email, full_name='Admin', role=AdminRole.objects.get(key=role_key),
                       scope_all=scope_all, scope_towns=list(towns), totp_confirmed=True,
                       totp_secret_encrypted=encrypt_secret(secret))
    acc.set_password(PASSWORD)
    acc.save()
    c = APIClient()
    ch = c.post(API + 'auth/login/', {'email': email, 'password': PASSWORD}, format='json').data['challenge']
    r = c.post(API + 'auth/verify/', {'challenge': ch, 'code': totp_code(secret, at=time.time())}, format='json')
    assert r.status_code == 200, r.data
    return c


@override_settings(DEBUG=False)
class DashboardTests(TestCase):
    def setUp(self):
        # Midday in India, so "20 minutes ago" is always still today.
        noon = datetime(2026, 12, 10, 12, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        patcher = mock.patch('django.utils.timezone.now', return_value=noon)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.n = 0
        self.buyer = self.user('buyer')
        self.nellore = self.shop('Nellore Biryani', 'Nellore')
        self.kavali = self.shop('Kavali Tiffins', 'Kavali')
        now = timezone.now()
        # Nellore today: 2 delivered (100 + 200), 1 cancelled (50), 1 waiting 20 min, 1 late
        self.order(self.nellore, '100', 'delivered', commission='10')
        self.order(self.nellore, '200', 'delivered', commission='20')
        self.order(self.nellore, '50', 'cancelled')
        self.order(self.nellore, '80', 'placed', at=now - timedelta(minutes=20))
        self.order(self.nellore, '90', 'preparing', at=now - timedelta(minutes=75))
        # unpaid online order must not count
        self.order(self.nellore, '999', 'placed', mode='online', paid='pending')
        # Kavali today: 1 delivered (500)
        self.order(self.kavali, '500', 'delivered', commission='50')
        # Nellore 3 days ago: 1 delivered (300) for the 7-day view
        self.order(self.nellore, '300', 'delivered', at=now - timedelta(days=3))
        dp_user = self.user('delivery_partner', town='Nellore')
        DeliveryPartner.objects.create(user=dp_user, status='approved', is_online=True)
        Refund.objects.create(order=Order.objects.filter(vendor=self.nellore, status='delivered').first(),
                              requested_by=self.buyer, reason='cold food')

    def user(self, kind, town=None):
        self.n += 1
        return User.objects.create(full_name=f'U{self.n}', phone_number=f'90000{self.n:05d}', user_type=kind, town=town)

    def shop(self, name, town):
        return Vendor.objects.create(user=self.user('vendor'), shop_name=name, category='restaurant',
                                     phone_number='9000011111', address='x', town=town)

    def order(self, vendor, amount, status, at=None, commission='0', mode='cod', paid='pending'):
        o = Order.objects.create(buyer=self.buyer, vendor=vendor, total_amount=Decimal(amount), status=status,
                                 commission_amount=Decimal(commission), delivery_address='x',
                                 payment_mode=mode, payment_status=paid)
        if at:
            Order.objects.filter(pk=o.pk).update(created_at=at)
        return o

    def test_super_admin_sees_all_towns(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'dashboard/').data
        k = d['kpis']
        self.assertEqual(k['orders']['value'], 6)          # 5 Nellore + 1 Kavali, unpaid excluded
        self.assertEqual(k['delivered']['value'], 3)
        self.assertEqual(k['cancelled']['value'], 1)
        self.assertEqual(k['sales']['value'], '970.00')    # 100+200+80+90+500
        self.assertEqual(k['commission']['value'], '80.00')
        self.assertEqual(d['towns'], ['Kavali', 'Nellore'])
        self.assertEqual(d['live']['placed'], 1)
        reasons = sorted(a['reason'] for a in d['attention'])
        self.assertEqual(reasons, ['Restaurant has not accepted', 'Running late'])
        self.assertEqual(d['partners']['online'], 1)
        self.assertEqual(d['refunds_waiting'], 1)
        self.assertEqual(d['top_restaurants'][0]['shop'], 'Kavali Tiffins')

    def test_town_filter_and_week(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'dashboard/?town=nellore&period=7d').data
        self.assertEqual(d['kpis']['orders']['value'], 6)   # 5 today + 1 three days ago
        self.assertEqual(len(d['trend']), 7)
        self.assertEqual(sum(t['orders'] for t in d['trend']), 6)

    def test_town_admin_only_sees_own_town(self):
        c = signed_in('town_admin', towns=['Kavali'])
        d = c.get(API + 'dashboard/').data
        self.assertEqual(d['kpis']['orders']['value'], 1)
        self.assertEqual(d['towns'], ['Kavali'])
        self.assertEqual(d['refunds_waiting'], 0)
        self.assertEqual(d['attention'], [])
        self.assertEqual(c.get(API + 'dashboard/?town=Nellore').status_code, 403)

    def test_money_hidden_without_finance(self):
        c = signed_in('support', scope_all=True)
        d = c.get(API + 'dashboard/').data
        self.assertNotIn('commission', d['kpis'])

    def test_needs_sign_in(self):
        self.assertIn(APIClient().get(API + 'dashboard/').status_code, (401, 403))
