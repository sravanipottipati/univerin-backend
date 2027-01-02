"""Flexible working hours (founder's addendum B, 12 Dec 2026).

Partners decide when to work. Online sessions are recorded for history and
analytics only: they never count as deliveries and never reduce earnings.
"""
from datetime import datetime, time, timedelta

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time

ACTIVE_DP_STATUSES = ['accepted', 'arrived_at_shop', 'picked_up', 'arrived_at_buyer']
NO_SIGNAL_MINUTES = 30
DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def active_delivery_count(user):
    from orders.models import Order
    return (Order.objects.filter(delivery_partner=user, dp_status__in=ACTIVE_DP_STATUSES)
            .exclude(status__in=['cancelled', 'rejected', 'delivered']).count())


def overlap_minutes(start, end, a, b):
    s, e = max(start, a), min(end, b)
    return max(0.0, (e - s).total_seconds() / 60)


def online_minutes(sessions, a, b, now=None):
    now = now or timezone.now()
    return sum(overlap_minutes(s.started_at, s.ended_at or now, a, b) for s in sessions)


def today_summary(dp):
    from .models import OnlineSession
    now = timezone.now()
    tz = timezone.get_current_timezone()
    start = datetime.combine(timezone.localdate(), time.min, tz)
    sessions = OnlineSession.objects.filter(partner=dp, started_at__lt=now).exclude(ended_at__lt=start)
    current = sessions.filter(ended_at__isnull=True).first()
    from billing.incentives import incentives_for
    return {'online_minutes': round(online_minutes(sessions, start, now, now)),
            'online_since': current.started_at.isoformat() if current and dp.is_online else None,
            'active_deliveries': active_delivery_count(dp.user),
            # Bonuses running now in the partner's town (shown as a banner in the app).
            'bonuses_now': incentives_for(dp.user.town or '', now)}


def preference_json(dp):
    from .models import AvailabilityPreference
    p = AvailabilityPreference.objects.filter(partner=dp).first()
    if not p:
        return {'days': [], 'start_time': None, 'end_time': None, 'preferred_town': dp.user.town or '',
                'unavailable_until': None, 'note': ''}
    return {'days': p.days, 'start_time': p.start_time and p.start_time.strftime('%H:%M'),
            'end_time': p.end_time and p.end_time.strftime('%H:%M'), 'preferred_town': p.preferred_town,
            'unavailable_until': p.unavailable_until and p.unavailable_until.isoformat(), 'note': p.note}


def save_preferences(dp, data):
    from .models import AvailabilityPreference
    days = data.get('days') or []
    if not isinstance(days, list) or any(not isinstance(d, int) or not 0 <= d <= 6 for d in days):
        return 'Days must be 0 (Mon) to 6 (Sun).'
    st = parse_time(data.get('start_time') or '') if data.get('start_time') else None
    et = parse_time(data.get('end_time') or '') if data.get('end_time') else None
    if bool(st) != bool(et):
        return 'Give both a start and an end time.'
    until = data.get('unavailable_until')
    until = parse_date(until) if until else None
    if until and until < timezone.localdate():
        return 'Choose today or a later date.'
    town = (data.get('preferred_town') or '').strip()
    if town:
        from adminpanel.towns import canonical_town
        town = canonical_town(town)
    p, _ = AvailabilityPreference.objects.get_or_create(partner=dp)
    p.days, p.start_time, p.end_time = sorted(set(days)), st, et
    p.preferred_town, p.unavailable_until = town[:100], until
    p.note = (data.get('note') or '')[:200]
    p.save()
    return None


def close_silent_sessions(now=None):
    """Partners whose app stopped sending location for 30 minutes are set offline
    (their phone is off or the app was closed). Returns how many."""
    from django.conf import settings
    from .models import DeliveryPartner
    # Founder, 2 Jan 2027: a partner stays Online until they switch Off. DP_NO_SIGNAL_MINUTES=0 = never drop.
    minutes = int(getattr(settings, 'DP_NO_SIGNAL_MINUTES', NO_SIGNAL_MINUTES))
    if minutes <= 0:
        return 0
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=minutes)
    from django.db.models import Q
    quiet = DeliveryPartner.objects.filter(is_online=True).filter(
        Q(location_updated_at__lt=cutoff) | Q(location_updated_at__isnull=True, updated_at__lt=cutoff))
    n = 0
    for dp in quiet.select_related('user'):
        if active_delivery_count(dp.user):
            continue  # never drop a partner in the middle of a delivery
        dp.is_online = False
        dp._offline_reason = 'no_signal'
        dp.save(update_fields=['is_online', 'updated_at'])
        n += 1
    return n
