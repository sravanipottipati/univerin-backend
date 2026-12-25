"""Ordering on the website, univerin.in/order (founder, 25 Dec 2026).

Shops, menus and search are already open to everyone. Paying from the website is allowed
only when WEB_ORDERING_ENABLED is on, or for the numbers in WEB_ORDERING_TEST_PHONES.
The website pays online only (no cash on delivery yet). Orders keep channel='web'.
"""
from django.conf import settings
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

CLOSED = 'Ordering on the website is not open yet. Please order from the UNIVERIN app.'


def web_allowed(user):
    if getattr(settings, 'WEB_ORDERING_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    tests = getattr(settings, 'WEB_ORDERING_TEST_PHONES', ())
    return bool(phone) and any(phone[-10:] == t[-10:] for t in tests)


class OptionalJWT(JWTAuthentication):
    """A bad or old token just means 'not signed in' here."""
    def authenticate(self, request):
        try:
            return super().authenticate(request)
        except Exception:
            return None


class WebOrderingStatusView(APIView):
    """GET /api/orders/web/status/ -> {"ordering": true|false, "message": ...}."""
    permission_classes = [AllowAny]
    authentication_classes = [OptionalJWT]

    def get(self, request):
        user = request.user if getattr(request.user, 'is_authenticated', False) else None
        on = web_allowed(user) if user else bool(getattr(settings, 'WEB_ORDERING_ENABLED', False))
        return Response({'ordering': on, 'message': '' if on else CLOSED})
