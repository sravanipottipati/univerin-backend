"""Restaurant login number change (founder, 15 Dec 2026)."""
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AuditLog
from adminpanel.test_dashboard import API, signed_in
from users.models import LoginNumberChange, User
from vendors.models import Vendor

URL = '/api/users/login-number/'
OLD, NEW = '9920000001', '9920000099'


@override_settings(DEBUG=False)
class LoginNumberTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create(full_name='O', phone_number=OLD, user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number=OLD, address='x', town='Kodur')
        self.c = APIClient(); self.c.force_authenticate(self.owner)
        p = patch('users.sms.send_otp_sms', return_value=True)
        self.sms = p.start(); self.addCleanup(p.stop)

    def start(self, **body):
        return self.c.post(URL, {'new_phone': NEW, **body}, format='json')

    def confirm(self, **body):
        return self.c.put(URL, body, format='json')

    def codes(self):
        c = LoginNumberChange.objects.filter(user=self.owner).latest('id')
        return c.new_code, c.old_code

    def phone(self):
        self.owner.refresh_from_db(); self.shop.refresh_from_db()
        return self.owner.phone_number

    def admin(self):
        c = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        return lambda action, **b: c.post(API + f'restaurants/{self.shop.id}/login-number/{action}/', b, format='json', **h), c

    def test_both_sims(self):
        self.assertTrue(self.start().data['needs_old_otp'])
        new, old = self.codes()
        self.assertEqual({a.args for a in self.sms.call_args_list}, {(NEW, new), (OLD, old)})
        self.assertEqual(self.confirm(new_otp=new).status_code, 400)                  # the old number must agree
        self.assertEqual(self.confirm(new_otp=new, old_otp='').status_code, 400)
        self.assertEqual(self.phone(), OLD)
        self.assertEqual(self.confirm(new_otp=new, old_otp=old).data['change']['status'], 'done')
        self.assertEqual((self.phone(), self.shop.phone_number), (NEW, NEW))
        self.assertEqual(self.confirm(new_otp=new, old_otp=old).status_code, 400)     # codes work once

    def test_lost_sim_waits_for_admin(self):
        self.assertFalse(self.start(old_lost=True).data['needs_old_otp'])
        self.assertEqual(self.confirm(new_otp=self.codes()[0]).data['change']['status'], 'pending')
        self.assertEqual(self.phone(), OLD)
        act, c = self.admin()
        self.assertEqual(c.get(API + f'restaurants/{self.shop.id}/').data['login_number']['pending']['new_phone'], NEW)
        self.assertEqual(act('approve').status_code, 400)                             # must say what was checked
        self.assertEqual(act('approve', reason='Aadhaar checked').status_code, 200)
        self.assertEqual(self.phone(), NEW)
        self.assertTrue(AuditLog.objects.filter(action='login_number_approve', reason='Aadhaar checked').exists())
        self.assertEqual(act('approve', reason='Aadhaar checked').status_code, 409)

    def test_admin_rejects(self):
        self.start(old_lost=True); self.confirm(new_otp=self.codes()[0])
        act, _ = self.admin()
        self.assertEqual(act('reject', reason='Documents do not match').status_code, 200)
        self.assertEqual(self.phone(), OLD)
        self.assertEqual(self.c.get(URL).data['last']['reason'], 'Documents do not match')

    def test_admin_helps_a_seller_who_cannot_log_in(self):
        act, _ = self.admin()
        self.assertEqual(act('start', new_phone=NEW, reason='Aadhaar checked').status_code, 200)
        self.sms.assert_called_once_with(NEW, self.codes()[0])
        self.assertEqual(self.confirm(new_otp=self.codes()[0]).status_code, 400)      # only the admin can finish it
        self.assertEqual(act('confirm', otp='000000').status_code, 400)
        self.assertEqual(act('confirm', otp=self.codes()[0]).status_code, 200)
        self.assertEqual(self.phone(), NEW)

    def test_number_already_used(self):
        User.objects.create(full_name='X', phone_number=NEW, user_type='buyer')
        self.assertEqual(self.start().status_code, 400)
        self.sms.assert_not_called()

    def test_number_taken_while_waiting(self):
        self.start(); new, old = self.codes()
        User.objects.create(full_name='X', phone_number=NEW, user_type='buyer')
        self.assertEqual(self.confirm(new_otp=new, old_otp=old).status_code, 400)
        self.assertEqual(self.phone(), OLD)

    def test_limits(self):
        for bad in ('123', '1234567890', OLD, ''):
            self.assertEqual(self.start(new_phone=bad).status_code, 400, bad)
        self.start(); new, old = self.codes()
        for _ in range(5):
            self.confirm(new_otp='000000', old_otp=old)
        self.assertEqual(self.confirm(new_otp=new, old_otp=old).status_code, 400)
        self.start(); new, old = self.codes()
        LoginNumberChange.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.confirm(new_otp=new, old_otp=old).status_code, 400)
        for _ in range(3):
            self.start()
        self.assertEqual(self.start().status_code, 429)
        self.assertEqual(self.phone(), OLD)

    def test_only_restaurants(self):
        self.c.force_authenticate(User.objects.create(full_name='B', phone_number='9920000005', user_type='buyer'))
        self.assertEqual(self.start().status_code, 403)
