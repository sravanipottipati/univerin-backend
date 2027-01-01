"""Admin API, Phase A: sign-in with password + authenticator code, sessions,
invitations, admin accounts, roles and the audit log.

All routes live under /api/admin-panel/ and use their own session cookie,
never the mobile apps' JWT tokens.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .auth import (ABSOLUTE_TIMEOUT, AdminPermission, AdminSessionAuthentication, audit,
                   clear_session_cookie, client_ip, set_session_cookie, user_agent)
from .models import AdminAccount, AdminInvitation, AdminRole, AdminSession, AuditLog, Region, Town
from .security import (decrypt_secret, encrypt_secret, hash_token, new_token, new_totp_secret,
                       otpauth_uri, verify_totp)

MAX_FAILED_LOGINS = 5
LOCK_TIME = timedelta(minutes=15)
IP_FAILURE_LIMIT = 20
INVITE_DAYS = 2
CHALLENGE_AGE = 300  # seconds to type the 6-digit code
SIGNER_SALT = 'adminpanel.login-challenge'
GENERIC_LOGIN_ERROR = 'Email or password is not correct.'


def portal_url():
    return getattr(settings, 'ADMIN_PORTAL_URL', 'https://univerin.in/admin').rstrip('/')


def account_json(a):
    return {
        'id': str(a.id), 'email': a.email, 'full_name': a.full_name, 'phone_number': a.phone_number,
        'designation': a.designation, 'status': a.status,
        'role': {'key': a.role.key, 'name': a.role.name, 'level': a.role.level},
        'permissions': a.role.permissions, 'scope_all': a.scope_all, 'scope_towns': a.scope_towns,
        'scope_regions': [{'id': r.id, 'name': r.name} for r in Region.objects.filter(id__in=a.scope_regions or [])],
        'two_factor': a.totp_confirmed,
        'last_login_at': a.last_login_at.isoformat() if a.last_login_at else None,
        'created_at': a.created_at.isoformat() if a.created_at else None,
    }


def start_session(request, account):
    """Create a session; return (response data, cookie token)."""
    token, csrf = new_token(), new_token()
    now = timezone.now()
    AdminSession.objects.create(
        account=account, token_hash=hash_token(token), csrf_hash=hash_token(csrf),
        expires_at=now + ABSOLUTE_TIMEOUT, last_seen_at=now,
        ip_address=client_ip(request), user_agent=user_agent(request))
    account.failed_logins, account.locked_until, account.last_login_at = 0, None, now
    account.save(update_fields=['failed_logins', 'locked_until', 'last_login_at', 'updated_at'])
    return {'admin': account_json(account), 'csrf': csrf}, token


def session_response(request, account, status_code=200):
    data, token = start_session(request, account)
    response = Response(data, status=status_code)
    set_session_cookie(response, token, secure=not settings.DEBUG)
    return response


def too_many_ip_failures(request):
    since = timezone.now() - LOCK_TIME
    return AuditLog.objects.filter(action='login_failed', ip_address=client_ip(request),
                                   created_at__gte=since).count() >= IP_FAILURE_LIMIT


def scope_within(actor, scope_all, towns, regions=()):
    """Can `actor` hand out this scope? A region counts as all of its towns."""
    if actor.scope_all:
        return True
    if scope_all:
        return False
    # Only regions the actor holds; a region may gain towns later.
    if not set(regions or []) <= set(actor.scope_regions or []):
        return False
    return all(actor.sees_town(t) for t in towns)


class PublicView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


class AdminView(APIView):
    authentication_classes = [AdminSessionAuthentication]
    permission_classes = [IsAuthenticated]


# ── Sign-in ─────────────────────────────────────────────────────────────────

class LoginView(PublicView):
    """Step 1: email + password. Returns a short-lived challenge for the code."""

    def post(self, request):
        if too_many_ip_failures(request):
            return Response({'error': 'Too many attempts. Try again in 15 minutes.'}, status=429)
        email = (request.data.get('email') or '').strip().lower()
        password = request.data.get('password') or ''
        account = AdminAccount.objects.select_related('role').filter(email__iexact=email).first()

        if account and account.is_locked():
            audit(request, 'login_blocked_locked', actor=account, entity='admin', entity_id=account.id)
            return Response({'error': 'Account locked after too many wrong attempts. Try again in 15 minutes.'}, status=423)

        code_off = getattr(settings, 'ADMIN_2FA_OFF', False)     # founder, 1 Jan 2027 (for now)
        if not account or not account.check_password(password) or not (account.totp_confirmed or code_off):
            if account:
                account.failed_logins += 1
                if account.failed_logins >= MAX_FAILED_LOGINS:
                    account.locked_until = timezone.now() + LOCK_TIME
                    account.failed_logins = 0
                account.save(update_fields=['failed_logins', 'locked_until', 'updated_at'])
            audit(request, 'login_failed', actor=account, entity='admin', entity_id=getattr(account, 'id', ''),
                  after={'email': email})
            return Response({'error': GENERIC_LOGIN_ERROR}, status=400)

        if not account.is_active:
            audit(request, 'login_blocked_suspended', actor=account, entity='admin', entity_id=account.id)
            return Response({'error': 'This admin account is suspended.'}, status=403)

        if code_off:
            # Founder, 1 Jan 2027: authenticator switched off for now (Railway ADMIN_2FA_OFF=True).
            audit(request, 'login', actor=account, entity='admin', entity_id=account.id, reason='authenticator off')
            return session_response(request, account)
        challenge = signing.dumps({'a': str(account.id), 'n': new_token(8)}, salt=SIGNER_SALT)
        return Response({'step': 'code', 'challenge': challenge})


class VerifyCodeView(PublicView):
    """Step 2: the 6-digit authenticator code. Starts the session."""

    def post(self, request):
        try:
            data = signing.loads(request.data.get('challenge') or '', salt=SIGNER_SALT, max_age=CHALLENGE_AGE)
        except signing.BadSignature:
            return Response({'error': 'Sign-in expired. Please enter your password again.'}, status=400)
        with transaction.atomic():
            account = (AdminAccount.objects.select_for_update().select_related('role')
                       .filter(id=data.get('a')).first())
            if not account or not account.is_active or account.is_locked():
                return Response({'error': GENERIC_LOGIN_ERROR}, status=400)
            step = verify_totp(decrypt_secret(account.totp_secret_encrypted),
                               request.data.get('code'), last_step=account.last_totp_step)
            if step is None:
                account.failed_logins += 1
                if account.failed_logins >= MAX_FAILED_LOGINS:
                    account.locked_until = timezone.now() + LOCK_TIME
                    account.failed_logins = 0
                account.save(update_fields=['failed_logins', 'locked_until', 'updated_at'])
                audit(request, 'login_failed', actor=account, entity='admin', entity_id=account.id,
                      reason='wrong authenticator code')
                return Response({'error': 'The 6-digit code is not correct.'}, status=400)
            account.last_totp_step = step
            account.save(update_fields=['last_totp_step', 'updated_at'])
        audit(request, 'login', actor=account, entity='admin', entity_id=account.id)
        return session_response(request, account)


class LogoutView(AdminView):
    def post(self, request):
        session = request.auth
        session.revoked_at, session.revoked_reason = timezone.now(), 'logout'
        session.save(update_fields=['revoked_at', 'revoked_reason'])
        audit(request, 'logout', entity='admin', entity_id=request.user.id)
        response = Response({'ok': True})
        clear_session_cookie(response)
        return response


class MeView(AdminView):
    """Who is signed in. Also hands out a fresh CSRF token after a page reload."""

    def get(self, request):
        csrf = new_token()
        request.auth.csrf_hash = hash_token(csrf)
        request.auth.save(update_fields=['csrf_hash'])
        return Response({'admin': account_json(request.user), 'csrf': csrf})


# ── Sessions ────────────────────────────────────────────────────────────────

class SessionsView(AdminView):
    def get(self, request):
        target = request.user
        if request.query_params.get('admin') and request.user.can('admins.manage'):
            target = AdminAccount.objects.filter(id=request.query_params['admin']).first() or target
        now = timezone.now()
        rows = target.sessions.filter(revoked_at__isnull=True, expires_at__gt=now)
        return Response({'sessions': [{
            'id': str(s.id), 'created_at': s.created_at.isoformat(), 'last_seen_at': s.last_seen_at.isoformat(),
            'ip_address': s.ip_address, 'user_agent': s.user_agent, 'current': s.id == request.auth.id,
        } for s in rows]})


class RevokeSessionView(AdminView):
    def post(self, request, session_id):
        session = AdminSession.objects.select_related('account', 'account__role').filter(id=session_id).first()
        if not session:
            return Response({'error': 'Not found'}, status=404)
        own = session.account_id == request.user.id
        if not own and not (request.user.can('admins.manage') and session.account.role.level > request.user.role.level):
            return Response({'error': 'Not allowed'}, status=403)
        if session.revoked_at is None:
            session.revoked_at, session.revoked_reason = timezone.now(), 'revoked'
            session.save(update_fields=['revoked_at', 'revoked_reason'])
            audit(request, 'session_revoked', entity='admin_session', entity_id=session.id,
                  after={'admin': session.account.email})
        return Response({'ok': True})


# ── Roles, admins, invitations ──────────────────────────────────────────────

class RolesView(AdminView):
    permission_classes = [AdminPermission.require('admins.view')]

    def get(self, request):
        roles = AdminRole.objects.filter(level__gt=request.user.role.level)
        return Response({'roles': [{'key': r.key, 'name': r.name, 'level': r.level,
                                    'permissions': r.permissions, 'description': r.description} for r in roles]})


class AdminsView(AdminView):
    permission_classes = [AdminPermission.require('admins.view')]

    def get(self, request):
        me = request.user
        rows = AdminAccount.objects.select_related('role')
        if not me.is_super_admin:
            rows = [a for a in rows.filter(role__level__gt=me.role.level)
                    if a.id == me.id or scope_within(me, a.scope_all, a.scope_towns, a.scope_regions)]
        return Response({'admins': [account_json(a) for a in rows]})


class AdminStatusView(AdminView):
    permission_classes = [AdminPermission.require('admins.manage')]

    def post(self, request, admin_id, action):
        if action not in ('suspend', 'reactivate'):
            return Response({'error': 'Unknown action'}, status=400)
        target = AdminAccount.objects.select_related('role').filter(id=admin_id).first()
        if not target:
            return Response({'error': 'Not found'}, status=404)
        if target.id == request.user.id or target.role.level <= request.user.role.level \
                or not scope_within(request.user, target.scope_all, target.scope_towns, target.scope_regions):
            return Response({'error': 'You cannot change this admin.'}, status=403)
        reason = (request.data.get('reason') or '').strip()
        if not reason:
            return Response({'error': 'Please give a reason.'}, status=400)
        before = target.status
        target.status = AdminAccount.STATUS_SUSPENDED if action == 'suspend' else AdminAccount.STATUS_ACTIVE
        target.save(update_fields=['status', 'updated_at'])
        if action == 'suspend':
            target.sessions.filter(revoked_at__isnull=True).update(revoked_at=timezone.now(), revoked_reason='suspended')
        audit(request, f'admin_{action}', entity='admin', entity_id=target.id,
              before={'status': before}, after={'status': target.status}, reason=reason)
        return Response({'admin': account_json(target)})


class InvitationsView(AdminView):
    permission_classes = [AdminPermission.require('admins.view')]

    def get(self, request):
        rows = AdminInvitation.objects.select_related('role', 'invited_by')
        if not request.user.is_super_admin:
            rows = rows.filter(invited_by=request.user)
        now = timezone.now()
        return Response({'invitations': [{
            'id': str(i.id), 'email': i.email, 'full_name': i.full_name, 'role': i.role.name,
            'scope_all': i.scope_all, 'scope_towns': i.scope_towns,
            'scope_regions': [r.name for r in Region.objects.filter(id__in=i.scope_regions or [])],
            'status': 'accepted' if i.accepted_at else 'revoked' if i.revoked_at else 'expired' if i.expires_at <= now else 'pending',
            'expires_at': i.expires_at.isoformat(), 'invited_by': getattr(i.invited_by, 'email', None),
        } for i in rows[:200]]})

    def post(self, request):
        me = request.user
        if not me.can('admins.invite'):
            return Response({'error': 'Not allowed'}, status=403)
        d = request.data
        email = (d.get('email') or '').strip().lower()
        full_name = (d.get('full_name') or '').strip()
        role = AdminRole.objects.filter(key=d.get('role')).first()
        scope_all = bool(d.get('scope_all'))
        towns = [t.strip() for t in (d.get('scope_towns') or []) if isinstance(t, str) and t.strip()]
        try:
            regions = sorted({int(r) for r in (d.get('scope_regions') or [])})
        except (TypeError, ValueError):
            return Response({'error': 'Unknown region.'}, status=400)
        if not email or '@' not in email or not full_name:
            return Response({'error': 'Name and a valid email are needed.'}, status=400)
        if not role or role.level <= me.role.level:
            return Response({'error': 'You can only invite roles below your own.'}, status=403)
        if regions and Region.objects.filter(id__in=regions).count() != len(regions):
            return Response({'error': 'Unknown region.'}, status=400)
        if not scope_all and not towns and not regions:
            return Response({'error': 'Choose at least one town or region, or all towns.'}, status=400)
        if not scope_within(me, scope_all, towns, regions):
            return Response({'error': 'You can only give access to your own towns.'}, status=403)
        if AdminAccount.objects.filter(email__iexact=email, totp_confirmed=True).exists():
            return Response({'error': 'An admin with this email already exists.'}, status=400)
        token = new_token()
        with transaction.atomic():
            AdminInvitation.objects.filter(email__iexact=email, accepted_at__isnull=True,
                                           revoked_at__isnull=True).update(revoked_at=timezone.now())
            inv = AdminInvitation.objects.create(
                email=email, full_name=full_name, phone_number=(d.get('phone_number') or '')[:15],
                designation=(d.get('designation') or '')[:120], role=role, scope_all=scope_all,
                scope_towns=towns, scope_regions=regions, token_hash=hash_token(token), invited_by=me,
                expires_at=timezone.now() + timedelta(days=INVITE_DAYS))
            audit(request, 'admin_invited', entity='invitation', entity_id=inv.id,
                  after={'email': email, 'role': role.key, 'scope_all': scope_all, 'towns': towns, 'regions': regions})
        # No email service is set up yet: the inviter shares this link privately.
        return Response({'id': str(inv.id), 'invite_link': f'{portal_url()}/accept?token={token}',
                         'expires_at': inv.expires_at.isoformat()}, status=201)


class RevokeInvitationView(AdminView):
    permission_classes = [AdminPermission.require('admins.invite')]

    def post(self, request, invitation_id):
        inv = AdminInvitation.objects.filter(id=invitation_id).first()
        if not inv or (not request.user.is_super_admin and inv.invited_by_id != request.user.id):
            return Response({'error': 'Not found'}, status=404)
        if inv.is_usable():
            inv.revoked_at = timezone.now()
            inv.save(update_fields=['revoked_at'])
            audit(request, 'invitation_revoked', entity='invitation', entity_id=inv.id)
        return Response({'ok': True})


# ── Accepting an invitation (public, needs the link token) ──────────────────

def invitation_from(token):
    inv = AdminInvitation.objects.select_related('role').filter(token_hash=hash_token(token or '')).first()
    return inv if inv and inv.is_usable() else None


class InvitationDetailView(PublicView):
    def post(self, request):
        inv = invitation_from(request.data.get('token'))
        if not inv:
            return Response({'error': 'This invitation link is not valid or has expired.'}, status=400)
        return Response({'email': inv.email, 'full_name': inv.full_name, 'role': inv.role.name})


class AcceptInvitationView(PublicView):
    """Step 1: choose a password. Returns the authenticator setup (QR)."""

    def post(self, request):
        inv = invitation_from(request.data.get('token'))
        if not inv:
            return Response({'error': 'This invitation link is not valid or has expired.'}, status=400)
        password = request.data.get('password') or ''
        try:
            validate_password(password)
            if len(password) < 10:
                raise ValidationError(['Use at least 10 characters.'])
        except ValidationError as exc:
            return Response({'error': ' '.join(exc.messages)}, status=400)
        secret = new_totp_secret()
        with transaction.atomic():
            account = AdminAccount.objects.select_for_update().filter(email__iexact=inv.email).first()
            if account and account.totp_confirmed:
                return Response({'error': 'An admin with this email already exists.'}, status=400)
            if account is None:
                account = AdminAccount(email=inv.email)
            account.full_name, account.phone_number, account.designation = inv.full_name, inv.phone_number, inv.designation
            account.role, account.scope_all, account.scope_towns = inv.role, inv.scope_all, inv.scope_towns
            account.scope_regions = inv.scope_regions
            account.invited_by, account.status = inv.invited_by, AdminAccount.STATUS_ACTIVE
            account.set_password(password)
            account.totp_secret_encrypted, account.totp_confirmed = encrypt_secret(secret), False
            account.save()
        return Response({'otpauth_uri': otpauth_uri(secret, account.email), 'secret': secret})


class ConfirmInvitationView(PublicView):
    """Step 2: the first authenticator code. Activates the account and signs in."""

    def post(self, request):
        inv = invitation_from(request.data.get('token'))
        if not inv:
            return Response({'error': 'This invitation link is not valid or has expired.'}, status=400)
        with transaction.atomic():
            account = AdminAccount.objects.select_for_update().select_related('role').filter(
                email__iexact=inv.email, totp_confirmed=False).first()
            if not account:
                return Response({'error': 'Please choose your password first.'}, status=400)
            step = verify_totp(decrypt_secret(account.totp_secret_encrypted), request.data.get('code'))
            if step is None:
                return Response({'error': 'The 6-digit code is not correct. Check the time on your phone.'}, status=400)
            account.totp_confirmed, account.last_totp_step = True, step
            account.save(update_fields=['totp_confirmed', 'last_totp_step', 'updated_at'])
            inv.accepted_at, inv.accepted_account = timezone.now(), account
            inv.save(update_fields=['accepted_at', 'accepted_account'])
            audit(request, 'invitation_accepted', actor=account, entity='invitation', entity_id=inv.id,
                  after={'email': account.email, 'role': account.role.key})
        return session_response(request, account, status_code=201)


# ── Audit log ───────────────────────────────────────────────────────────────

class AuditLogView(AdminView):
    permission_classes = [AdminPermission.require('audit.view')]

    def get(self, request):
        rows = AuditLog.objects.all()
        action = request.query_params.get('action')
        if action:
            rows = rows.filter(action=action)
        before_id = request.query_params.get('before')
        if before_id and before_id.isdigit():
            rows = rows.filter(id__lt=int(before_id))
        rows = list(rows[:100])
        return Response({'entries': [{
            'id': r.id, 'at': r.created_at.isoformat(), 'actor': r.actor_email, 'role': r.actor_role,
            'action': r.action, 'entity': r.entity, 'entity_id': r.entity_id,
            'before': r.before, 'after': r.after, 'reason': r.reason, 'ip': r.ip_address,
        } for r in rows], 'next_before': rows[-1].id if len(rows) == 100 else None})
