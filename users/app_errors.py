"""App crash and error reports (founder, 22 Dec 2026): "App crash aithe reports record ayyela pettu ...
error yento immediately telisela".

POST /api/users/app-errors/  sent by the app when something breaks, also before login. The app makes
the code (E-7K2QD) itself, so it can show it at once, even with no internet, and send the report later.
Same message and place = one group, counted; the admin page lists groups with how often and for whom.
"""
import hashlib
import re

from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AppErrorEvent, AppErrorGroup

PER_HOUR = 30            # reports one phone (or one person) may send in an hour; the rest are dropped
CODE = re.compile(r'^E-[A-Z0-9]{4,8}$')


def clean(v, n):
    return ' '.join(str(v or '').split())[:n]


def fingerprint(message, stack):
    """Numbers, ids and line positions change between phones; the message and the first frames do not."""
    msg = re.sub(r'\d+', '#', message.lower())
    frames = [re.sub(r':\d+(:\d+)?', '', l.strip()) for l in stack.splitlines() if l.strip()][:3]
    return hashlib.sha256('\n'.join([msg, *frames]).encode()).hexdigest()


def signed_in(request):
    user = getattr(request, 'user', None)
    return user if user is not None and user.is_authenticated else None


def too_many(request):
    user = signed_in(request)
    who = f'u{user.pk}' if user else (
        request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip() or request.META.get('REMOTE_ADDR', ''))
    key = f'app-errors:{who}:{timezone.now():%Y%m%d%H}'
    n = cache.get(key, 0) + 1
    cache.set(key, n, 3700)
    return n > PER_HOUR


class AppErrorReportView(APIView):
    permission_classes = [AllowAny]

    def get_authenticators(self):
        from rest_framework_simplejwt.authentication import JWTAuthentication

        class Optional(JWTAuthentication):
            def authenticate(self, request):
                try:
                    return super().authenticate(request)
                except Exception:
                    return None
        return [Optional()]

    def post(self, request):
        d = request.data
        code = str(d.get('code') or '').upper()
        message = clean(d.get('message'), 500)
        if not CODE.match(code) or not message:
            return Response({'error': 'Not a valid report.'}, status=400)
        if too_many(request):
            return Response({'ok': True, 'dropped': True})   # the phone must not keep retrying
        stack = str(d.get('stack') or '')[:4000]
        now = timezone.now()
        when = parse_datetime(str(d.get('happened_at') or '')) or now
        if when > now or (now - when).days > 30:
            when = now
        user = signed_in(request)
        screen, version = clean(d.get('screen'), 80), clean(d.get('app_version'), 20)
        if AppErrorEvent.objects.filter(code=code, happened_at__gte=now - timezone.timedelta(days=30)).exists():
            return Response({'ok': True, 'code': code})       # sent twice (no answer the first time)
        group, made = AppErrorGroup.objects.get_or_create(
            fingerprint=fingerprint(message, stack),
            defaults={'message': message, 'stack': stack, 'screen': screen, 'first_seen': when, 'last_seen': when})
        group.count += 1
        group.last_seen = max(group.last_seen, when)
        group.last_version = version or group.last_version
        group.resolved_at, group.resolved_by = None, ''       # it happened again: open again
        group.save()
        town = ''
        if user:
            from .feedback import town_of
            town = town_of(user)
        AppErrorEvent.objects.create(group=group, user=user, code=code, fatal=d.get('fatal') is True, screen=screen,
                                     app_version=version, platform=clean(d.get('platform'), 20), device=clean(d.get('device'), 80),
                                     role=user.user_type if user else '', town=town, happened_at=when)
        return Response({'ok': True, 'code': code}, status=201)
