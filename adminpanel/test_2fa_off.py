"""Admin sign-in without the authenticator code, behind ADMIN_2FA_OFF (founder, 1 Jan 2027)."""
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import AdminAccount, AdminRole, AuditLog
from .security import encrypt_secret, new_totp_secret
from .test_dashboard import API, PASSWORD


def account(email='sir@univerin.in', active=True):
    acc = AdminAccount(email=email, full_name='Sir', role=AdminRole.objects.get(key='super_admin'), scope_all=True,
                       totp_confirmed=True, totp_secret_encrypted=encrypt_secret(new_totp_secret()))
    if not active:
        acc.status = 'suspended'
    acc.set_password(PASSWORD)
    acc.save()
    return acc


@override_settings(DEBUG=False)
class CodeOffTests(TestCase):
    def login(self, c, email='sir@univerin.in', password=PASSWORD):
        return c.post(API + 'auth/login/', {'email': email, 'password': password}, format='json')

    def test_default_still_asks_for_the_code(self):
        account()
        r = self.login(APIClient())
        self.assertEqual(r.data['step'], 'code')

    @override_settings(ADMIN_2FA_OFF=True)
    def test_off_signs_in_with_password_only(self):
        account()
        c = APIClient()
        r = self.login(c)
        self.assertEqual(r.status_code, 200)
        self.assertIn('admin', r.data)
        self.assertEqual(c.get(API + 'auth/me/').status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='login', reason='authenticator off').exists())

    @override_settings(ADMIN_2FA_OFF=True)
    def test_off_still_needs_the_right_password_and_an_active_account(self):
        account()
        account('old@univerin.in', active=False)
        self.assertEqual(self.login(APIClient(), password='wrong').status_code, 400)
        self.assertEqual(self.login(APIClient(), email='old@univerin.in').status_code, 403)
