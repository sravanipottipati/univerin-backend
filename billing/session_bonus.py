"""Daily bonus for delivery partners (founder's incentive specification, phase 1, 18 Dec 2026).

A session is one full day, midnight to midnight, India time. Only the highest milestone
reached is paid, never the sum. After midnight the finished day becomes PartnerReward rows;
a reward over the town's monthly budget, or with many orders from one customer, waits for an
admin. Approved rewards are paid in the next partner settlement, on their own line.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import BonusPlan, PartnerEarning, PartnerReward, TownBonus

D0 = Decimal('0')
# The founder's final amounts; used until a Super Admin saves another plan.
DEFAULT_TIERS = [{'min': 5, 'amount': '30'}, {'min': 8, 'amount': '75'}, {'min': 10, 'amount': '125'},
                 {'min': 15, 'amount': '200'}, {'min': 18, 'amount': '250'}, {'min': 20, 'amount': '300'}]
LAST_DAY_KEY = 'daily-bonus-last-day'
CATCH_UP_DAYS = 7
SAME_CUSTOMER = 4         # a multi-shop order is at most 3 orders of one customer


def plan_for(day):
    return BonusPlan.objects.filter(effective_from__lte=day).first()


def tiers_for(day):
    plan = plan_for(day)
    return plan.tiers if plan else DEFAULT_TIERS


def reached(tiers, count):
    """The highest milestone for this many deliveries, or None."""
    return max((t for t in tiers if t['min'] <= count), key=lambda t: t['min'], default=None)


def coming(tiers, count):
    return min((t for t in tiers if t['min'] > count), key=lambda t: t['min'], default=None)


def day_bounds(day):
    tz = timezone.get_current_timezone()
    return datetime.combine(day, time.min, tz), datetime.combine(day + timedelta(days=1), time.min, tz)


def deliveries(town, day):
    """Genuine completed deliveries of the day in this town, oldest first. The partner's own orders do not count."""
    a, b = day_bounds(day)
    rows = (PartnerEarning.objects.filter(town__iexact=town, delivered_at__gte=a, delivered_at__lt=b, order__status='delivered')
            .select_related('order').order_by('delivered_at'))
    return [e for e in rows if e.order.buyer_id != e.partner_id]


def month_of(day):
    first = day.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1)


def committed(town, day):
    """Approved rewards of this town in the month of `day`."""
    a, b = month_of(day)
    # Only daily bonuses use the town's bonus budget (rider referrals have their own rule, 28 Dec 2026).
    return PartnerReward.objects.filter(town__iexact=town, day__gte=a, day__lt=b, status='approved', kind='session').aggregate(s=Sum('amount'))['s'] or D0


def close_day(town_bonus, day):
    """Make the rewards of one finished day. Safe to run again. Returns the new rewards."""
    if not town_bonus.runs_on(day):
        return []
    plan, tiers = plan_for(day), tiers_for(day)
    per = defaultdict(list)
    for e in deliveries(town_bonus.town, day):
        per[e.partner_id].append(e)
    wins = []
    for partner_id, done in per.items():
        tier = reached(tiers, len(done))
        if tier and Decimal(str(tier['amount'])) > 0:
            wins.append((done[tier['min'] - 1].delivered_at, partner_id, done, tier))
    made = []
    with transaction.atomic():
        # One run at a time for a town, so the budget is counted correctly.
        TownBonus.objects.select_for_update().get(pk=town_bonus.pk)
        spent = committed(town_bonus.town, day)
        for _, partner_id, done, tier in sorted(wins, key=lambda w: (w[0], str(w[1]))):   # who reached it first
            event = f'session:{town_bonus.town.lower()}:{day}:{partner_id}'
            if PartnerReward.objects.filter(event_id=event).exists():
                continue
            amount = Decimal(str(tier['amount']))
            same = Counter(e.order.buyer_id for e in done).most_common(1)[0][1]
            code = 'same_customer' if same >= SAME_CUSTOMER else 'budget' if spent + amount > town_bonus.monthly_budget else ''
            made.append(PartnerReward.objects.create(
                event_id=event, partner_id=partner_id, town=town_bonus.town, day=day, deliveries=len(done), amount=amount,
                status='held' if code else 'approved', reason_code=code,
                detail={'milestone': tier['min'], 'plan': plan.pk if plan else 'founder', 'most_from_one_customer': same}))
            if not code:
                spent += amount
    return made


def run_daily(now=None):
    """Called often by the worker: from 00:15 closes yesterday, and days missed while it was down."""
    from django.conf import settings
    from adminpanel.models import AdminSetting
    if getattr(settings, 'RIDER_PAY_FOOD_SHARE_ONLY', False):
        return []                            # founder, 30 Dec 2026: no daily bonus
    now = timezone.localtime(now or timezone.now())
    if (now.hour, now.minute) < (0, 15):
        return []
    yesterday = now.date() - timedelta(days=1)
    saved = AdminSetting.objects.filter(key=LAST_DAY_KEY).first()
    last = date.fromisoformat(saved.value['day']) if saved else None
    if last and last >= yesterday:
        return []
    day = max(last + timedelta(days=1), yesterday - timedelta(days=CATCH_UP_DAYS - 1)) if last else yesterday
    made, towns = [], list(TownBonus.objects.exclude(runs_from__isnull=True))
    while day <= yesterday:
        for t in towns:
            made += close_day(t, day)
        day += timedelta(days=1)
    AdminSetting.objects.update_or_create(key=LAST_DAY_KEY, defaults={'value': {'day': str(yesterday)}})
    return made


# ── What the partner sees ─────────────────────────────────────────────────
def progress(user, day=None):
    """Today's bonus for the partner's app, or None when their town has no daily bonus."""
    from django.conf import settings
    if getattr(settings, 'RIDER_PAY_FOOD_SHARE_ONLY', False):
        return None                          # the app hides the daily bonus card
    day = day or timezone.localdate()
    t = TownBonus.objects.filter(town__iexact=(user.town or '').strip()).first()
    if t is None or not t.runs_on(day):
        return None
    tiers, done = tiers_for(day), sum(1 for e in deliveries(t.town, day) if e.partner_id == user.pk)
    now, nxt = reached(tiers, done), coming(tiers, done)
    return {'done': done, 'amount': str(now['amount']) if now else '0',
            'next': nxt and {'at': nxt['min'], 'amount': str(nxt['amount']), 'left': nxt['min'] - done},
            'tiers': [{'min': x['min'], 'amount': str(x['amount'])} for x in tiers],
            'budget_over': committed(t.town, day) >= t.monthly_budget}


def reward_state(r):
    if r.status != 'approved':
        return r.status
    return 'paid' if r.settlement_line_id and r.settlement_line.status == 'paid' else 'approved'


def recent(user, limit=15):
    return [{'day': r.day.isoformat(), 'kind': r.kind, 'deliveries': r.deliveries, 'amount': str(r.amount), 'state': reward_state(r),
             'reason': r.reason_code if r.status != 'approved' else ''}
            for r in PartnerReward.objects.filter(partner=user).select_related('settlement_line')[:limit]]


def unpaid(user):
    """Approved rewards whose money has not been sent yet."""
    return (PartnerReward.objects.filter(partner=user, status='approved').exclude(settlement_line__status='paid')
            .aggregate(s=Sum('amount'))['s'] or D0)
