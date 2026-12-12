"""Simple attempt limits for the open (no-login) account endpoints (Phase 9, 12 Dec 2026).

Uses the shared database cache, like the OTP login limits in users/views.py.
"""
from django.core.cache import cache

WINDOW = 900  # 15 minutes


def client_ip(request):
    fwd = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
    return fwd or request.META.get('REMOTE_ADDR') or 'unknown'


def blocked(key, limit):
    return (cache.get(key) or 0) >= limit


def hit(key):
    if cache.get(key) is None:
        cache.set(key, 1, timeout=WINDOW)
    else:
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=WINDOW)


def clear(key):
    cache.delete(key)
