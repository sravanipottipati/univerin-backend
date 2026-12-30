"""Monthly rider recognition and festival milestones (founder's Delivery Partner Rewards Guide, 28 Dec 2026).

Monthly status, for each calendar month (India time), from the rider's delivered orders:
  Bronze  below Silver      no fixed cash reward
  Silver  40 or more        Rs 300
  Gold    100 or more       Rs 750
Only the status reached is paid (Gold is Rs 750, not 750 + 300). "Monthly status also considers ... customer
feedback and service quality": a rider whose average customer rating that month is below 3.5 (from at least 5
ratings) is held for an admin to check, never refused automatically.

Gold Champion of the Month: Rs 500 for the top Gold rider of each town (most deliveries; then the better rating).

Festival milestones: during a festival campaign (an IncentiveRule of kind 'festival' with milestones), a rider's
eligible deliveries in one day earn the highest milestone reached, for example Rs 100 at 8 or Rs 200 at 12.

All rewards become PartnerReward rows and are paid in the next partner settlement on their own line.
Monthly status and the champion run only with MONTHLY_REWARDS_ENABLED; festival milestones run whenever an admin
has created a festival campaign with milestones.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Count
from django.utils import timezone

from .models import IncentiveRule, PartnerEarning, PartnerReward

TIERS = [('gold', 100, Decimal('750')), ('silver', 40, Decimal('300'))]       # highest first
CHAMPION = Decimal('500')
LOW_RATING, MIN_RATINGS = 3.5, 5
MONTH_KEY = 'monthly-status-last'
FESTIVAL_KEY = 'festival-milestone-last-day'


def on():
    return bool(getattr(settings, 'MONTHLY_REWARDS_ENABLED', False)) and not only_food_share()


def only_food_share():
    return bool(getattr(settings, 'RIDER_PAY_FOOD_SHARE_ONLY', False))


def month_bounds(y, m):
    tz = timezone.get_current_timezone()
    a = timezone.make_aware(datetime(y, m, 1), tz)
    b = timezone.make_aware(datetime(y + (m == 12), m % 12 + 1, 1), tz)
    return a, b


def status_for(count):
    for key, need, amount in TIERS:
        if count >= need:
            return key, amount
    return 'bronze', Decimal('0')


def counts(y, m):
    """{partner_id: (deliveries, town)} for one month."""
    a, b = month_bounds(y, m)
    out = {}
    for row in (PartnerEarning.objects.filter(delivered_at__gte=a, delivered_at__lt=b, order__status='delivered')
                .values('partner_id', 'town').annotate(n=Count('id'))):
        n, town = out.get(row['partner_id'], (0, row['town']))
        out[row['partner_id']] = (n + row['n'], town if n >= row['n'] else row['town'])
    return out


def ratings(y, m):
    from orders.models import Review
    a, b = month_bounds(y, m)
    return {r['delivery_partner_id']: (r['avg'], r['n']) for r in
            Review.objects.filter(created_at__gte=a, created_at__lt=b, dp_rating__isnull=False, delivery_partner__isnull=False)
            .values('delivery_partner_id').annotate(avg=Avg('dp_rating'), n=Count('id'))}


def close_month(y, m):
    """Make the month's status and champion rewards. Safe to run again. Returns the new rewards."""
    per, stars, made = counts(y, m), ratings(y, m), []
    last_day = month_bounds(y, m)[1].date() - timedelta(days=1)
    golds = defaultdict(list)
    with transaction.atomic():
        for partner_id, (n, town) in per.items():
            key, amount = status_for(n)
            if amount <= 0:
                continue
            avg, rated = stars.get(partner_id, (None, 0))
            low = avg is not None and rated >= MIN_RATINGS and avg < LOW_RATING
            reward, new = PartnerReward.objects.get_or_create(event_id=f'monthly:{y}-{m:02d}:{partner_id}', defaults={
                'partner_id': partner_id, 'kind': 'monthly', 'town': town or '', 'day': last_day, 'deliveries': n, 'amount': amount,
                'status': 'held' if low else 'approved', 'reason_code': 'quality' if low else '',
                'detail': {'status': key, 'month': f'{y}-{m:02d}', 'rating': avg and round(float(avg), 2), 'ratings': rated}})
            if new:
                made.append(reward)
            if key == 'gold' and not low:
                golds[(town or '').strip().lower()].append((n, float(avg or 0), partner_id, town))
        for town_key, rows in golds.items():
            if not town_key:
                continue
            n, avg, partner_id, town = sorted(rows, key=lambda r: (-r[0], -r[1], str(r[2])))[0]
            reward, new = PartnerReward.objects.get_or_create(event_id=f'champion:{y}-{m:02d}:{town_key}', defaults={
                'partner_id': partner_id, 'kind': 'champion', 'town': town, 'day': last_day, 'deliveries': n, 'amount': CHAMPION,
                'status': 'approved', 'detail': {'month': f'{y}-{m:02d}', 'rating': round(avg, 2)}})
            if new:
                made.append(reward)
    return made


def festival_rules_for(day):
    a = timezone.make_aware(datetime.combine(day, time.min))
    b = a + timedelta(days=1)
    return [r for r in IncentiveRule.objects.filter(kind='festival').exclude(milestones=[])
            if (not r.starts_at or r.starts_at < b) and (not r.ends_at or r.ends_at > a)]


def close_festival_day(day):
    """Festival milestones for one finished day. Safe to run again."""
    made = []
    rules = festival_rules_for(day)
    if not rules:
        return made
    a = timezone.make_aware(datetime.combine(day, time.min))
    b = a + timedelta(days=1)
    rows = list(PartnerEarning.objects.filter(delivered_at__gte=a, delivered_at__lt=b, order__status='delivered'))
    for rule in rules:
        steps = sorted(({'min': int(x['min']), 'amount': Decimal(str(x['amount']))} for x in rule.milestones), key=lambda x: x['min'])
        per = defaultdict(list)
        for e in rows:
            if any(int(d.get('rule_id') or 0) == rule.id for d in (e.incentive_detail or [])):
                per[e.partner_id].append(e)
        for partner_id, done in per.items():
            got = [s for s in steps if len(done) >= s['min']]
            if not got or got[-1]['amount'] <= 0:
                continue
            reward, new = PartnerReward.objects.get_or_create(event_id=f'festival:{rule.id}:{day}:{partner_id}', defaults={
                'partner_id': partner_id, 'kind': 'festival', 'town': done[0].town, 'day': day, 'deliveries': len(done),
                'amount': got[-1]['amount'], 'status': 'approved', 'detail': {'campaign': rule.name, 'milestone': got[-1]['min']}})
            if new:
                made.append(reward)
    return made


def run_daily(now=None):
    """Called by the worker. Festival milestones for yesterday; on the 1st (from 00:30) the month that ended."""
    from adminpanel.models import AdminSetting
    now = timezone.localtime(now or timezone.now())
    if (now.hour, now.minute) < (0, 30):
        return []
    made, yesterday = [], now.date() - timedelta(days=1)
    seen = AdminSetting.objects.filter(key=FESTIVAL_KEY).first()
    if only_food_share():
        return []                            # founder, 30 Dec 2026: no festival milestones or monthly rewards
    if not seen or seen.value.get('day') != str(yesterday):
        made += close_festival_day(yesterday)
        AdminSetting.objects.update_or_create(key=FESTIVAL_KEY, defaults={'value': {'day': str(yesterday)}})
    if on():
        prev = (now.date().replace(day=1) - timedelta(days=1))
        tag = f'{prev.year}-{prev.month:02d}'
        done = AdminSetting.objects.filter(key=MONTH_KEY).first()
        if not done or done.value.get('month') != tag:
            made += close_month(prev.year, prev.month)
            AdminSetting.objects.update_or_create(key=MONTH_KEY, defaults={'value': {'month': tag}})
    return made


def month_progress(user, today=None):
    """This month so far, for the rider's app: status, deliveries, and what is next."""
    today = today or timezone.localdate()
    n = counts(today.year, today.month).get(user.pk, (0, ''))[0]
    key, amount = status_for(n)
    nxt = next(((k, need, amt) for k, need, amt in reversed(TIERS) if n < need), None)
    return {'enabled': on(), 'status': key, 'deliveries': n, 'reward': str(amount),
            'next': nxt and {'status': nxt[0], 'at': nxt[1], 'left': nxt[1] - n, 'reward': str(nxt[2])},
            'champion': str(CHAMPION)}
