import time
from datetime import timedelta
from io import StringIO
from urllib.parse import parse_qs, urlparse

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .auth import COOKIE_NAME
from .models import AdminAccount, AdminInvitation, AdminRole, AdminSession, AuditLog
from .security import decrypt_secret, totp_code, verify_totp

API = '/api/admin-panel/'
PASSWORD = 'Strong-pass-2026!'


def token_from(link):
    return parse_qs(urlparse(link).query)['token'][0]


def code(secret, ahead=0):
    return totp_code(secret, at=time.time() + 30 * ahead)


@override_settings(DEBUG=False)
class AdminPanelTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    # helpers ---------------------------------------------------------------
    def onboard(self, token, client=None):
        """Accept an invitation fully; returns (client, csrf, secret)."""
        client = client or APIClient()
        r = client.post(API + 'invite/accept/', {'token': token, 'password': PASSWORD}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        secret = r.data['secret']
        r = client.post(API + 'invite/confirm/', {'token': token, 'code': code(secret)}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        return client, r.data['csrf'], secret

    def bootstrap(self, email='sir@univerin.in'):
        out = StringIO()
        call_command('bootstrap_super_admin', email=email, name='Founder', stdout=out)
        link = [l for l in out.getvalue().splitlines() if 'token=' in l][0]
        return token_from(link)

    def super_admin(self):
        return self.onboard(self.bootstrap())

    def invite(self, client, csrf, **data):
        body = {'email': 'town@univerin.in', 'full_name': 'Town Lead', 'role': 'town_admin',
                'scope_towns': ['Nellore']}
        body.update(data)
        return client.post(API + 'invitations/', body, format='json', HTTP_X_ADMIN_CSRF=csrf)

    # roles & bootstrap -----------------------------------------------------
    def test_roles_seeded(self):
        self.assertTrue(AdminRole.objects.filter(key='super_admin', permissions=['*']).exists())
        self.assertGreaterEqual(AdminRole.objects.count(), 13)

    def test_bootstrap_only_once(self):
        self.super_admin()
        with self.assertRaises(CommandError):
            self.bootstrap('other@univerin.in')

    def test_onboarding_creates_session_and_encrypts_secret(self):
        client, csrf, secret = self.super_admin()
        acc = AdminAccount.objects.get(email='sir@univerin.in')
        self.assertTrue(acc.totp_confirmed)
        self.assertNotIn(secret, acc.totp_secret_encrypted)
        self.assertEqual(decrypt_secret(acc.totp_secret_encrypted), secret)
        self.assertNotIn(PASSWORD, acc.password_hash)
        r = client.get(API + 'auth/me/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['admin']['role']['key'], 'super_admin')
        cookie = client.cookies[COOKIE_NAME]
        self.assertTrue(cookie['httponly'])
        self.assertTrue(cookie['secure'])
        self.assertEqual(cookie['samesite'], 'Strict')

    def test_invitation_link_single_use(self):
        token = self.bootstrap()
        self.onboard(token)
        r = APIClient().post(API + 'invite/accept/', {'token': token, 'password': PASSWORD}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_expired_invitation(self):
        token = self.bootstrap()
        AdminInvitation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        r = APIClient().post(API + 'invite/details/', {'token': token}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_weak_password_refused(self):
        token = self.bootstrap()
        r = APIClient().post(API + 'invite/accept/', {'token': token, 'password': 'abc12345'}, format='json')
        self.assertEqual(r.status_code, 400)

    # sign-in ---------------------------------------------------------------
    def test_login_needs_password_and_code(self):
        _, _, secret = self.super_admin()
        c = APIClient()
        r = c.post(API + 'auth/login/', {'email': 'SIR@univerin.in', 'password': PASSWORD}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(COOKIE_NAME, c.cookies)  # no session before the code
        challenge = r.data['challenge']
        r = c.post(API + 'auth/verify/', {'challenge': challenge, 'code': '000000'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = c.post(API + 'auth/verify/', {'challenge': challenge, 'code': code(secret, 1)}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(c.get(API + 'auth/me/').status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='login').exists())

    def test_code_cannot_be_reused(self):
        _, _, secret = self.super_admin()
        used = code(secret, 1)
        for expected in (200, 400):
            c = APIClient()
            ch = c.post(API + 'auth/login/', {'email': 'sir@univerin.in', 'password': PASSWORD}, format='json').data['challenge']
            r = c.post(API + 'auth/verify/', {'challenge': ch, 'code': used}, format='json')
            self.assertEqual(r.status_code, expected)

    def test_wrong_password_same_message_and_lockout(self):
        self.super_admin()
        c = APIClient()
        r1 = c.post(API + 'auth/login/', {'email': 'nobody@x.in', 'password': 'x'}, format='json')
        r2 = c.post(API + 'auth/login/', {'email': 'sir@univerin.in', 'password': 'wrong'}, format='json')
        self.assertEqual(r1.data, r2.data)
        for _ in range(4):
            c.post(API + 'auth/login/', {'email': 'sir@univerin.in', 'password': 'wrong'}, format='json')
        r = c.post(API + 'auth/login/', {'email': 'sir@univerin.in', 'password': PASSWORD}, format='json')
        self.assertEqual(r.status_code, 423)

    def test_bad_challenge(self):
        r = APIClient().post(API + 'auth/verify/', {'challenge': 'forged', 'code': '123456'}, format='json')
        self.assertEqual(r.status_code, 400)

    # sessions & csrf -------------------------------------------------------
    def test_change_without_csrf_refused(self):
        client, csrf, _ = self.super_admin()
        r = client.post(API + 'invitations/', {'email': 'a@b.in', 'full_name': 'A', 'role': 'support',
                                               'scope_all': True}, format='json')
        self.assertEqual(r.status_code, 403)
        r = self.invite(client, 'wrong-token')
        self.assertEqual(r.status_code, 403)

    def test_idle_session_ends(self):
        client, _, _ = self.super_admin()
        AdminSession.objects.update(last_seen_at=timezone.now() - timedelta(minutes=16))
        self.assertIn(client.get(API + 'auth/me/').status_code, (401, 403))

    def test_logout_revokes(self):
        client, csrf, _ = self.super_admin()
        cookie = client.cookies[COOKIE_NAME].value
        self.assertEqual(client.post(API + 'auth/logout/', HTTP_X_ADMIN_CSRF=csrf).status_code, 200)
        other = APIClient()
        other.cookies[COOKIE_NAME] = cookie
        self.assertIn(other.get(API + 'auth/me/').status_code, (401, 403))

    def test_jwt_users_cannot_reach_admin(self):
        self.assertIn(APIClient().get(API + 'admins/').status_code, (401, 403))

    # invitations & hierarchy -----------------------------------------------
    def test_super_admin_invites_town_admin_with_scope(self):
        client, csrf, _ = self.super_admin()
        r = self.invite(client, csrf)
        self.assertEqual(r.status_code, 201, r.data)
        town_client, town_csrf, _ = self.onboard(token_from(r.data['invite_link']))
        me_data = town_client.get(API + 'auth/me/').data
        self.assertEqual(me_data['admin']['scope_towns'], ['Nellore'])
        town_csrf = me_data['csrf']  # /me hands out a fresh CSRF token
        # Town admin cannot invite an equal role, nor outside their towns, nor see the audit log.
        r = self.invite(town_client, town_csrf, email='t2@univerin.in')
        self.assertEqual((r.status_code, r.data['error']), (403, 'You can only invite roles below your own.'))
        r = self.invite(town_client, town_csrf, email='s@univerin.in', role='support', scope_towns=['Guntur'])
        self.assertEqual((r.status_code, r.data['error']), (403, 'You can only give access to your own towns.'))
        r = self.invite(town_client, town_csrf, email='s@univerin.in', role='support', scope_all=True)
        self.assertEqual((r.status_code, r.data['error']), (403, 'You can only give access to your own towns.'))
        r = self.invite(town_client, town_csrf, email='s@univerin.in', role='support')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(town_client.get(API + 'audit/').status_code, 403)

    def test_nobody_can_invite_super_admin(self):
        client, csrf, _ = self.super_admin()
        r = self.invite(client, csrf, role='super_admin')
        self.assertEqual((r.status_code, r.data['error']), (403, 'You can only invite roles below your own.'))

    def test_suspend_needs_reason_and_ends_sessions(self):
        client, csrf, _ = self.super_admin()
        link = self.invite(client, csrf).data['invite_link']
        town_client, _, _ = self.onboard(token_from(link))
        target = AdminAccount.objects.get(email='town@univerin.in')
        url = API + f'admins/{target.id}/suspend/'
        self.assertEqual(client.post(url, {}, format='json', HTTP_X_ADMIN_CSRF=csrf).status_code, 400)
        r = client.post(url, {'reason': 'Left the company'}, format='json', HTTP_X_ADMIN_CSRF=csrf)
        self.assertEqual(r.status_code, 200)
        self.assertIn(town_client.get(API + 'auth/me/').status_code, (401, 403))
        entry = AuditLog.objects.get(action='admin_suspend')
        self.assertEqual(entry.reason, 'Left the company')
        self.assertEqual(entry.actor_email, 'sir@univerin.in')

    def test_cannot_suspend_self(self):
        client, csrf, _ = self.super_admin()
        me = AdminAccount.objects.get(email='sir@univerin.in')
        r = client.post(API + f'admins/{me.id}/suspend/', {'reason': 'x'}, format='json', HTTP_X_ADMIN_CSRF=csrf)
        self.assertEqual((r.status_code, r.data.get('error')), (403, 'You cannot change this admin.'))

    # audit log -------------------------------------------------------------
    def test_audit_log_is_append_only(self):
        self.super_admin()
        entry = AuditLog.objects.first()
        entry.reason = 'changed'
        with self.assertRaises(Exception):
            entry.save()
        with self.assertRaises(Exception):
            entry.delete()

    def test_audit_list(self):
        client, _, _ = self.super_admin()
        r = client.get(API + 'audit/')
        self.assertEqual(r.status_code, 200)
        actions = {e['action'] for e in r.data['entries']}
        self.assertIn('invitation_accepted', actions)


class TotpTests(TestCase):
    def test_rfc6238_vector(self):
        # RFC 6238 SHA1 test secret "12345678901234567890" in base32, T=59 -> 94287082 (last 6 digits)
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
        self.assertEqual(totp_code(secret, at=59), '287082')
        self.assertEqual(verify_totp(secret, '287082', at=59), 1)
        self.assertIsNone(verify_totp(secret, '287082', last_step=1, at=59))
