"""Is a shop open right now? (Founder, 12 Dec 2026)

A shop is open when the seller's Open switch is on AND, if the seller has set
timings: today is not the weekly holiday, the time is between opening and
closing (closing may be after midnight), and it is not inside a break.
Shops without timings follow the switch only, as before.
"""
import re
from datetime import datetime, time, timedelta

from django.utils import timezone

TIME_RE = re.compile(r'^\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])\s*$')
DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
MAX_BREAKS = 5


def parse(text):
    """'2:30 PM' → time(14, 30); None when empty or invalid."""
    m = TIME_RE.match(text or '')
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3).upper()
    if not 1 <= h <= 12 or mi > 59:
        return None
    h = h % 12 + (12 if ap == 'PM' else 0)
    return time(h, mi)


def fmt(t):
    return t.strftime('%I:%M %p').lstrip('0')


def _minutes(t):
    return t.hour * 60 + t.minute


def _inside(now_m, start_m, end_m):
    """Is now within [start, end), where end may be past midnight?"""
    if start_m == end_m:
        return True  # open all day
    if start_m < end_m:
        return start_m <= now_m < end_m
    return now_m >= start_m or now_m < end_m


def clean_breaks(raw, opening=None, closing=None):
    """Validate the seller's breaks; returns (list, error)."""
    if raw in (None, ''):
        return [], None
    if not isinstance(raw, list):
        return None, 'Breaks must be a list.'
    if len(raw) > MAX_BREAKS:
        return None, f'You can add up to {MAX_BREAKS} breaks.'
    out, spans = [], []
    o, c = parse(opening), parse(closing)
    for b in raw:
        s, e = parse((b or {}).get('start')), parse((b or {}).get('end'))
        if not s or not e:
            return None, 'Each break needs a start and an end time, like 2:00 PM.'
        if s == e:
            return None, 'A break must end after it starts.'
        if o and c and not (_inside(_minutes(s), _minutes(o), _minutes(c))):
            return None, f'The break {fmt(s)}–{fmt(e)} starts outside shop hours.'
        sm, em = _minutes(s), _minutes(e)
        if em < sm and not (o and c and _minutes(c) < _minutes(o)):
            return None, f'The break {fmt(s)}–{fmt(e)} ends before it starts.'
        for (a, z) in spans:
            if sm < z and a < em:
                return None, 'Breaks must not overlap.'
        spans.append((sm, em))
        out.append({'start': fmt(s), 'end': fmt(e)})
    out.sort(key=lambda b: _minutes(parse(b['start'])))
    return out, None


def status(vendor, at=None):
    """{'open': bool, 'reason': 'open'|'switched_off'|'holiday'|'before_opening'|'after_closing'|'break',
    'opens_at': '4:00 PM' or 'Tomorrow 9:00 AM' or None}"""
    if not vendor.is_open:
        return {'open': False, 'reason': 'switched_off', 'opens_at': None}
    o, c = parse(vendor.opening_time), parse(vendor.closing_time)
    if not o or not c:
        return {'open': True, 'reason': 'open', 'opens_at': None}
    now = timezone.localtime(at or timezone.now())
    now_m, om, cm = _minutes(now.time()), _minutes(o), _minutes(c)
    overnight = cm < om
    # The "shop day" started yesterday when we are past midnight in an overnight shift.
    shop_day = now.date() - timedelta(days=1) if overnight and now_m < cm else now.date()
    off = vendor.weekly_off if vendor.weekly_off in DAYS else None

    def next_opening(after_date):
        d = after_date
        for _ in range(8):
            d += timedelta(days=1)
            if DAYS[d.weekday()] != off:
                label = 'Tomorrow' if d == now.date() + timedelta(days=1) else DAYS[d.weekday()]
                return f'{label} {fmt(o)}'
        return None

    if off and DAYS[shop_day.weekday()] == off:
        return {'open': False, 'reason': 'holiday', 'opens_at': next_opening(shop_day)}
    if not _inside(now_m, om, cm):
        if not overnight and now_m < om:
            return {'open': False, 'reason': 'before_opening', 'opens_at': fmt(o)}
        return {'open': False, 'reason': 'after_closing', 'opens_at': next_opening(shop_day)}
    for b in vendor.breaks or []:
        s, e = parse(b.get('start')), parse(b.get('end'))
        if s and e and _inside(now_m, _minutes(s), _minutes(e)):
            return {'open': False, 'reason': 'break', 'opens_at': fmt(e)}
    return {'open': True, 'reason': 'open', 'opens_at': None}


def closed_message(st):
    if st['reason'] == 'switched_off':
        return 'This shop is closed right now.'
    if st['reason'] == 'break':
        return f"This shop is on a break. It opens again at {st['opens_at']}."
    return f"This shop is closed now. It opens {('at ' if st['opens_at'] and st['opens_at'][0].isdigit() else '')}{st['opens_at'] or 'later'}."
