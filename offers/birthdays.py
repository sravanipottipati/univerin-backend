"""Birthday offer (founder, 19 Dec 2026): the buyer gives the day and month once in the app (never the year).

On the birthday the buyer gets one reward, valid a few days. To stop made-up birthdays it must be saved
some days before, it cannot be changed by the buyer, and one counted order is needed first.
Switch: BUYER_REWARDS_PART3_ENABLED, with invite a friend.
"""
import calendar
import logging
from datetime import date, datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import rewards as rw
from .invites import on
from .models import Birthday, BuyerReward, RewardOccasion
from .service import CouponError

log = logging.getLogger(__name__)
BEFORE_DAYS = 7        # a birthday saved later than this counts from next year
CATCH_UP_DAYS = 2      # the worker was down on the day


def enabled(user):
    return on() and rw.enabled(user) and user.user_type == 'buyer' and rw.plan_now().birthday_amount > 0


def save(buyer, day, month):
    try:
        day, month = int(day), int(month)
        date(2024, month, day)               # a leap year, so 29 February is fine
    except (TypeError, ValueError):
        raise CouponError('Choose a day and a month.')
    if not enabled(buyer):
        raise CouponError('The birthday offer is not open for you now.')
    try:
        with transaction.atomic():
            return Birthday.objects.create(buyer=buyer, day=day, month=month)
    except IntegrityError:
        raise CouponError('Your birthday is already saved. To correct it, contact us.')




def run(now=None):
    """From the worker, every few minutes. Safe to run again."""
    if not on():
        return
    now = now or timezone.now()
    plan, today = rw.plan_now(), timezone.localdate(now)
    if plan.birthday_amount <= 0:
        return
    for back in range(CATCH_UP_DAYS + 1):
        d = today - timedelta(days=back)
        days = [d.day] + ([29] if (d.month, d.day) == (2, 28) and not calendar.isleap(d.year) else [])
        saved_by = timezone.make_aware(datetime.combine(d - timedelta(days=BEFORE_DAYS), time.max))
        for b in Birthday.objects.filter(month=d.month, day__in=days, created_at__lte=saved_by).select_related('buyer'):
            try:
                _give(b, plan, f'B{d.year}', now)
            except Exception:
                log.exception('Birthday reward failed for %s', b.pk)


def _give(b, plan, period, now):
    if not b.buyer.is_active or not enabled(b.buyer) or BuyerReward.objects.filter(buyer=b.buyer, month=period).exists():
        return
    last = (RewardOccasion.objects.filter(cycle__buyer=b.buyer, removed_at__isnull=True).select_related('cycle', 'order')
            .order_by('-counted_at').first())
    if last is None:
        return
    with transaction.atomic():
        town = rw.town_row(last.cycle.town, lock=True)
        if not town or not town.is_on or rw.budget(town, now)['left'] < plan.birthday_amount:
            return
        if BuyerReward.objects.filter(buyer=b.buyer, month=period).exists():
            return
        rw._told([rw.make(town, b.buyer, 'birthday', plan.birthday_amount, plan, None, now, month=period, cycle=last.cycle,
                          occasion=last, min_order=plan.birthday_min, days=plan.birthday_days)])


def for_buyer(buyer):
    if not enabled(buyer):
        return None
    plan, b = rw.plan_now(), Birthday.objects.filter(buyer=buyer).first()
    return {'amount': str(plan.birthday_amount), 'min': str(plan.birthday_min), 'days': plan.birthday_days, 'before': BEFORE_DAYS,
            'day': b and b.day, 'month': b and b.month}
