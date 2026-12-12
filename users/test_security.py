from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from users.models import PasswordResetOTP, User
from users.permissions import is_platform_admin


class SignupAndAdminTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_cannot_sign_up_as_admin(self):
        c = APIClient()
        r = c.post('/api/users/register/', {'full_name': 'X', 'phone_number': '9860000001', 'password': 'secret12',
                                            'user_type': 'admin'}, format='json')
        self.assertEqual(r.status_code, 400)
        with patch('users.views.req', create=True):
            c.post('/api/users/send-register-otp/', {'phone_number': '9860000002', 'user_type': 'admin'}, format='json')
        self.assertEqual(User.objects.get(phone_number='9860000002').user_type, 'buyer')

    def test_admin_type_alone_gives_no_admin_rights(self):
        u = User.objects.create(full_name='Fake', phone_number='9860000003', user_type='admin')
        self.assertFalse(is_platform_admin(u))
        c = APIClient(); c.force_authenticate(u)
        self.assertEqual(c.get('/api/users/admin/sellers/').status_code, 403)
        u.is_admin = True; u.save()
        self.assertTrue(is_platform_admin(u))


class AttemptLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create(full_name='R', phone_number='9860000010', user_type='vendor')
        self.u.set_password('right-pass'); self.u.save()

    def test_password_login_locks_after_5_wrong(self):
        c = APIClient()
        for _ in range(5):
            self.assertEqual(c.post('/api/users/login/', {'phone_number': '9860000010', 'password': 'wrong'}, format='json').status_code, 401)
        self.assertEqual(c.post('/api/users/login/', {'phone_number': '9860000010', 'password': 'right-pass'}, format='json').status_code, 429)

    def test_reset_otp_guessing_is_stopped(self):
        PasswordResetOTP.objects.create(user=self.u, otp='123456', expires_at=__import__('django.utils.timezone', fromlist=['now']).now() + __import__('datetime').timedelta(minutes=30))
        c = APIClient()
        for guess in ('000001', '000002', '000003', '000004', '000005'):
            c.post('/api/users/verify-otp/', {'phone_number': '9860000010', 'otp': guess}, format='json')
        r = c.post('/api/users/reset-password/', {'phone_number': '9860000010', 'otp': '123456', 'new_password': 'hacked1'}, format='json')
        self.assertEqual(r.status_code, 429)
        self.assertFalse(PasswordResetOTP.objects.filter(user=self.u, is_used=False).exists())   # OTP cancelled
        self.u.refresh_from_db()
        self.assertTrue(self.u.check_password('right-pass'))

    def test_forgot_password_sms_limit(self):
        c = APIClient()
        codes = [c.post('/api/users/forgot-password/', {'phone_number': '9860000010'}, format='json').status_code for _ in range(4)]
        self.assertEqual(codes[-1], 429)
