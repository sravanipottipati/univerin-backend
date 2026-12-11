"""Admin session authentication, CSRF check, permissions and audit helper."""
from datetime import timedelta

from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from .models import AdminSession, AuditLog
from .security import hash_token, tokens_match

COOKIE_NAME = 'univ_admin'
COOKIE_PATH = '/api/admin-panel/'
CSRF_HEADER = 'HTTP_X_ADMIN_CSRF'
IDLE_TIMEOUT = timedelta(minutes=15)
ABSOLUTE_TIMEOUT = timedelta(hours=8)
SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    ip = forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR')
    return ip or None


def user_agent(request):
    return (request.META.get('HTTP_USER_AGENT') or '')[:300]


def audit(request, action, actor=None, entity='', entity_id='', before=None, after=None, reason=''):
    actor = actor or getattr(request, 'admin', None)
    AuditLog.objects.create(
        actor=actor,
        actor_email=getattr(actor, 'email', '') or '',
        actor_role=getattr(getattr(actor, 'role', None), 'key', '') or '',
        action=action, entity=entity, entity_id=str(entity_id or ''),
        before=before, after=after, reason=reason or '',
        ip_address=client_ip(request), user_agent=user_agent(request),
    )


def set_session_cookie(response, token, secure):
    response.set_cookie(COOKIE_NAME, token, max_age=int(ABSOLUTE_TIMEOUT.total_seconds()),
                        path=COOKIE_PATH, secure=secure, httponly=True, samesite='Strict')


def clear_session_cookie(response):
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, samesite='Strict')


class AdminSessionAuthentication(BaseAuthentication):
    """Reads the admin session cookie. Unsafe requests must also send the CSRF header."""

    def authenticate(self, request):
        token = request.COOKIES.get(COOKIE_NAME)
        if not token:
            return None
        session = (AdminSession.objects.select_related('account', 'account__role')
                   .filter(token_hash=hash_token(token), revoked_at__isnull=True).first())
        now = timezone.now()
        if session is None or session.expires_at <= now or session.last_seen_at + IDLE_TIMEOUT <= now:
            raise exceptions.AuthenticationFailed('Your admin session has ended. Please sign in again.')
        account = session.account
        if not account.is_active:
            session.revoked_at, session.revoked_reason = now, 'account_suspended'
            session.save(update_fields=['revoked_at', 'revoked_reason'])
            raise exceptions.AuthenticationFailed('This admin account is suspended.')
        if request.method not in SAFE_METHODS and not tokens_match(request.META.get(CSRF_HEADER, ''), session.csrf_hash):
            raise exceptions.PermissionDenied('Security check failed. Please reload the page.')
        if now - session.last_seen_at > timedelta(seconds=60):
            session.last_seen_at = now
            session.save(update_fields=['last_seen_at'])
        request._request.admin = account
        request._request.admin_session = session
        return (account, session)

    def authenticate_header(self, request):
        return 'AdminSession'


class AdminPermission(BasePermission):
    """Use as `permission_classes = [AdminPermission.require('admins.invite')]`."""
    required = None

    @classmethod
    def require(cls, permission):
        return type(f'Admin_{permission}', (cls,), {'required': permission})

    def has_permission(self, request, view):
        account = request.user
        if not getattr(account, 'is_authenticated', False) or not hasattr(account, 'role'):
            return False
        return self.required is None or account.can(self.required)
