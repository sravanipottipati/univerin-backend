"""Buyer rewards (founder's specification, 19 Dec 2026).

Part 1: first order and repeat orders. Part 2: bigger orders, and Silver and Gold coupons;
it has its own switch, BUYER_REWARDS_PART2_ENABLED. Part 3: invite a friend, in invites.py.

A reward is a discount on one later order, paid by UNIVERIN. Only delivered and paid food orders
from Model A restaurants count, in towns the Super Admin switched on. One payment counts once,
even with many shops. The month's budget is taken when a reward is given; when it is used up no
new reward is given, but rewards already given still work.

Off unless BUYER_REWARDS_ENABLED, or the buyer is in BUYER_REWARDS_TEST_PHONES. It also needs the
new billing, because the discount goes through the billing engine as `univerin_funded`.
"""
import logging
import secrets
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import BuyerReward, RewardCycle, RewardEvent, RewardOccasion, RewardPlan, RewardTown, founder_order_steps
from .service import CouponError, money

log = logging.getLogger(__name__)
D0 = Decimal('0')
# The founder's amounts; used until a Super Admin saves another plan.
FOUNDER_PLAN = SimpleNamespace(pk=None, first_amount=Decimal('15'), cycle_days=60, min_order=Decimal('199'), valid_days=30,
                               milestones=[{'at': 3, 'amount': '15'}, {'at': 5, 'amount': '20'}, {'at': 10, 'amount': '30'}],
                               order_steps=founder_order_steps(), order_cap=Decimal('15'), silver_at=5, silver_amount=Decimal('10'),
                               gold_at=12, gold_amount=Decimal('20'), level_days=90,
                               invite_amount=Decimal('25'), invite_min=Decimal('199'), invite_month_max=10,
                               birthday_amount=Decimal('50'), birthday_min=Decimal('499'), birthday_days=7)
NOT_FOOD = ('vegetables', 'fruits', 'dairy', 'grocery', 'supermarket')
CATCH_UP = timedelta(days=3)
RETURNED_MIN = timedelta(days=3)      # a reward given back after a cancelled order stays usable at least this long
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def enabled(user):
    from billing.config import billing_v2_enabled
    if user is None or not billing_v2_enabled(user):
        return False
    return (getattr(settings, 'BUYER_REWARDS_ENABLED', False)
            or user.phone_number in getattr(settings, 'BUYER_REWARDS_TEST_PHONES', ()))


def part2():
    return getattr(settings, 'BUYER_REWARDS_PART2_ENABLED', False)


def plan_now():
    return RewardPlan.objects.first() or FOUNDER_PLAN


def town_row(town, lock=False):
    from adminpanel.towns import canonical_town
    town = canonical_town(town)                  # a village name, like Utukuru, is its town
    rows = RewardTown.objects.select_for_update() if lock else RewardTown.objects
    return rows.filter(town__iexact=(town or '').strip()).first()


def _log(reward, kind, order=None, note=''):
    RewardEvent.objects.create(reward=reward, kind=kind, amount=reward.amount, order=order, note=note[:300])


# ── Budget ────────────────────────────────────────────────────────────────
def month_start(now=None):
    return timezone.localtime(now or timezone.now()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def budget(town, now=None):
    """This month's money in a town: used, given but not used yet, and left."""
    now = now or timezone.now()
    start = month_start(now)
    rows = BuyerReward.objects.filter(town__iexact=town.town, issued_at__gte=start)
    total = lambda qs: qs.aggregate(s=Sum('amount'))['s'] or D0
    used = total(rows.filter(status='used'))
    used += total(RewardEvent.objects.filter(reward__town__iexact=town.town, kind='used_again', created_at__gte=start))
    waiting = total(rows.filter(status='active', expires_at__gt=now))
    return {'budget': town.monthly_budget, 'used': used, 'waiting': waiting, 'left': max(D0, town.monthly_budget - used - waiting)}


# ── Earning ───────────────────────────────────────────────────────────────
def _model_a(order):
    b = getattr(order, 'pricing_breakdown', None)
    return b is not None and b.pricing_model == 'A'


def _refunded(order):
    """The whole order was refunded (a part refund still counts)."""
    r = getattr(order, 'refund', None)
    return (r is not None and r.status in ('approved', 'processed')
            and (r.amount_paise is None or r.amount_paise >= int(order.total_amount * 100)))


# Founder, 30 Dec 2026: the referral and the first-order reward work with every restaurant, Model A or B.
ANY_SHOP_KINDS = ('invite', 'invited', 'first')


def counts(order, any_model=False):
    return (order.status == 'delivered' and order.delivered_at is not None and (any_model or _model_a(order)) and not _refunded(order)
            and (order.payment_mode == 'cod' or order.payment_status == 'paid')
            and order.vendor.category not in NOT_FOOD
            and order.buyer_id not in (order.vendor.user_id, order.delivery_partner_id))


def _key(order):
    return f'multi:{order.multi_checkout_id}' if order.multi_checkout_id else f'order:{order.pk}'


def _had_order_before(order):
    from orders.models import Order
    rows = Order.objects.filter(buyer_id=order.buyer_id, status='delivered').exclude(pk=order.pk)
    rows = rows.filter(Q(delivered_at__isnull=True) | Q(delivered_at__lt=order.delivered_at))
    if order.multi_checkout_id:
        rows = rows.exclude(multi_checkout_id=order.multi_checkout_id)
    return any(not _refunded(o) for o in rows.select_related('refund')[:20])


def _first_any(order, now):
    """The first-order reward from a restaurant that is not on Model A. Safe to run again (one per buyer)."""
    plan = plan_now()
    if plan.first_amount <= 0 or _had_order_before(order):
        return []
    with transaction.atomic():
        town = town_row(order.vendor.town, lock=True)
        if town is None or not town.is_on or town.on_since is None or order.delivered_at < town.on_since:
            return []
        if BuyerReward.objects.filter(buyer=order.buyer, kind='first').exclude(status='reversed').exists():
            return []
        if budget(town, now)['left'] < plan.first_amount:
            return []
        return [make(town, order.buyer, 'first', Decimal(plan.first_amount), plan, order, now, source_order=order)]


def on_delivered(order_id, now=None):
    """Count a delivered order and give the rewards it reaches. Safe to run again. Returns the new rewards."""
    from orders.models import Order
    from . import invites
    now = now or timezone.now()
    order = (Order.objects.select_related('buyer', 'vendor', 'pricing_breakdown', 'refund').filter(pk=order_id).first())
    if order is None or not enabled(order.buyer):
        return []
    if not counts(order):
        # Not a Model A order: only the first-order reward and a friend's invite reward come from it.
        if not counts(order, any_model=True):
            return []
        return _told(_first_any(order, now) + invites.friend_ordered_any(order, now))
    with transaction.atomic():
        town = town_row(order.vendor.town, lock=True)          # one at a time in a town: budget and milestones stay right
        if town is None or not town.is_on or town.on_since is None or order.delivered_at < town.on_since:
            return []
        plan, at = plan_now(), order.delivered_at
        known = RewardOccasion.objects.select_related('cycle', 'cycle__buyer').filter(key=_key(order)).first()
        if known:
            # Already counted. Another shop's food in the same payment can still earn its own bigger-order reward.
            made = []
            if known.removed_at is None:
                made = _give(town, known, plan, _bigger_order(known, plan, order), order, now) + invites.friend_ordered(town, known, plan, order, now)
            return _told(made)
        cycle = RewardCycle.objects.filter(buyer=order.buyer, town=town.town, starts_at__lte=at, ends_at__gt=at).first()
        if cycle is None:
            ends = at + timedelta(days=plan.cycle_days)
            later = RewardCycle.objects.filter(buyer=order.buyer, town=town.town, starts_at__gt=at).order_by('starts_at').first()
            cycle = RewardCycle.objects.create(buyer=order.buyer, town=town.town, milestones=plan.milestones, starts_at=at,
                                               ends_at=min(ends, later.starts_at) if later else ends)
        occasion = RewardOccasion.objects.create(key=_key(order), cycle=cycle, order=order, counted_at=at)
        made = _give_due(town, cycle, occasion, plan, order, now) + invites.friend_ordered(town, occasion, plan, order, now)
    return _told(made)


def _told(made):
    for r in made:
        transaction.on_commit(lambda r=r: _tell(r))
    return made


def _bigger_order(occasion, plan, order):
    """By this shop's own food value, after the shop's discount and before GST. Values of two shops are never added up."""
    if not part2() or BuyerReward.objects.filter(kind='order', source_order=order).exists():
        return []
    value = order.pricing_breakdown.food_taxable_value
    amount = max((Decimal(str(s['amount'])) for s in plan.order_steps if value >= s['min']), default=D0)
    given = occasion.rewards.filter(kind='order').exclude(status='reversed').aggregate(s=Sum('amount'))['s'] or D0
    amount = min(amount, plan.order_cap - given)
    return [('order', 0, amount)] if amount > 0 else []


def level(buyer, plan, now):
    """(successful payments in the last 90 days, 'gold' / 'silver' / '')."""
    n = RewardOccasion.objects.filter(cycle__buyer=buyer, removed_at__isnull=True, counted_at__gt=now - timedelta(days=plan.level_days)).count()
    return n, 'gold' if n >= plan.gold_at else 'silver' if n >= plan.silver_at else ''


def _level_coupon(buyer, plan, now):
    """One coupon in a calendar month, by the level when it is given."""
    if not part2():
        return []
    name = level(buyer, plan, now)[1]
    amount = {'gold': plan.gold_amount, 'silver': plan.silver_amount}.get(name, D0)
    if amount <= 0 or BuyerReward.objects.filter(buyer=buyer, month=_month(now)).exclude(status='reversed').exists():
        return []
    return [(name, 0, Decimal(amount))]


def _month(now):
    return f'{timezone.localtime(now):%Y-%m}'


def _give_due(town, cycle, occasion, plan, order, now):
    due = []
    if (plan.first_amount > 0 and not _had_order_before(order)
            and not BuyerReward.objects.filter(buyer=cycle.buyer, kind='first').exclude(status='reversed').exists()):
        due.append(('first', 0, Decimal(plan.first_amount)))
    done = cycle.occasions.filter(removed_at__isnull=True).count()
    have = set(cycle.rewards.filter(kind='repeat').exclude(status='reversed').values_list('milestone', flat=True))
    due += [('repeat', m['at'], Decimal(str(m['amount']))) for m in cycle.milestones if m['at'] <= done and m['at'] not in have]
    due += _level_coupon(cycle.buyer, plan, now) + _bigger_order(occasion, plan, order)
    return _give(town, occasion, plan, due, order, now)


def _give(town, occasion, plan, due, order, now):
    left, made = budget(town, now)['left'] if due else D0, []
    cycle = occasion.cycle
    for kind, milestone, amount in due:
        if amount > left:
            continue          # budget used up: a milestone is given with the next order once there is budget again
        left -= amount
        made.append(make(town, cycle.buyer, kind, amount, plan, order, now, milestone=milestone, cycle=cycle, occasion=occasion,
                         source_order=order if kind == 'order' else None, month=_month(now) if kind in ('silver', 'gold') else ''))
    return made


def make(town, buyer, kind, amount, plan, order, now, min_order=None, days=None, **more):
    reward = BuyerReward.objects.create(
        code='RW' + ''.join(secrets.choice(ALPHABET) for _ in range(10)), buyer=buyer, town=town.town, kind=kind, amount=amount,
        min_order=plan.min_order if min_order is None else min_order, plan_id=plan.pk, issued_at=now,
        expires_at=now + timedelta(days=days or plan.valid_days), **more)
    _log(reward, 'issued', order)
    return reward


def _tell(reward):
    try:
        from orders.views import create_notification
        title = f'Happy birthday! ₹{reward.amount:.0f} off for you' if reward.kind == 'birthday' else f'You got ₹{reward.amount:.0f} off'
        create_notification(reward.buyer, 'reward', title,
                            f'Use it on your next food order of ₹{reward.min_order:.0f} or more before '
                            f'{timezone.localtime(reward.expires_at):%d %b %Y}. See Offers and rewards in your profile.')
    except Exception:
        log.exception('Reward notification failed')


def delivered_soon(order_id):
    """Called when an order is delivered. A problem here must never stop a delivery; the worker tries again."""
    try:
        on_delivered(order_id)
    except Exception:
        log.exception('Buyer reward failed for order %s', order_id)


# ── Using a reward ────────────────────────────────────────────────────────
def headline(reward):
    return f'₹{reward.amount:.0f} off on food of ₹{reward.min_order:.0f} or more'


def name(reward):
    if reward.kind == 'repeat':
        return f'{reward.milestone} orders reward'
    return {'first': 'First order reward', 'order': 'Bigger order reward', 'silver': 'Silver reward', 'gold': 'Gold reward',
            'invite': 'Friend invite reward', 'invited': 'Friend invite reward',
            'birthday': 'Birthday reward'}[reward.kind]


def find(code, buyer):
    code = (code or '').strip().upper().replace(' ', '')
    return BuyerReward.objects.filter(code=code, buyer=buyer).first() if code and buyer is not None else None


def check(reward, vendor, buyer, food_value, now=None):
    """The discount for this order, or CouponError with the reason."""
    from billing.choice import effective_model
    if not enabled(buyer) or reward.buyer_id != buyer.pk:
        raise CouponError('This reward cannot be used now.')
    if reward.status == 'used':
        raise CouponError('You have already used this reward.')
    if reward.status != 'active' or reward.expires_at <= (now or timezone.now()):
        raise CouponError('This reward has expired.')
    if (vendor.town or '').strip().lower() != reward.town.strip().lower():
        raise CouponError(f'This reward is only for restaurants in {reward.town}.')
    if (effective_model(vendor) != 'A' and reward.kind not in ANY_SHOP_KINDS) or vendor.category in NOT_FOOD:
        raise CouponError('Rewards cannot be used at this restaurant.')
    if money(food_value) < reward.min_order:
        raise CouponError(f'This reward needs food worth at least ₹{reward.min_order:.0f} before GST.')
    return reward.amount


def usable(vendor, buyer, food_value):
    """Rewards that work on this order: the biggest first, then the one that ends first."""
    if not enabled(buyer):
        return []
    out = []
    for r in BuyerReward.objects.filter(buyer=buyer, status='active', expires_at__gt=timezone.now()).order_by('-amount', 'expires_at'):
        try:
            check(r, vendor, buyer, food_value)
        except CouponError:
            continue
        out.append(r)
    return out


def record_for_order(order, info):
    """The buyer already accepted this price, so the order keeps it even if the reward just ended."""
    with transaction.atomic():
        r = BuyerReward.objects.select_for_update().filter(pk=info.get('id'), buyer=order.buyer).first()
        if r is None or r.used_order_id == order.pk or r.events.filter(kind='used_again', order=order).exists():
            return
        if r.status == 'used':
            _log(r, 'used_again', order, 'Two orders were paid at the same time with one reward.')
            return
        r.status, r.used_order, r.used_at = 'used', order, timezone.now()
        r.save(update_fields=['status', 'used_order', 'used_at'])
        _log(r, 'used', order)


def release_for_order(order, reason=''):
    """Order cancelled or rejected: the buyer gets the reward back."""
    with transaction.atomic():
        for r in BuyerReward.objects.select_for_update().filter(used_order=order, status='used'):
            r.status, r.used_order, r.used_at = 'active', None, None
            r.expires_at = max(r.expires_at, timezone.now() + RETURNED_MIN)
            r.save(update_fields=['status', 'used_order', 'used_at', 'expires_at'])
            _log(r, 'returned', order, reason)


# ── Worker ────────────────────────────────────────────────────────────────
def sweep(now=None):
    """Every few minutes: orders missed at delivery, full refunds and expired rewards."""
    from orders.models import Order
    now = now or timezone.now()
    for town in RewardTown.objects.filter(is_on=True, on_since__isnull=False):
        rows = (Order.objects.filter(vendor__town__iexact=town.town, status='delivered', pricing_breakdown__pricing_model='A',
                                     delivered_at__gte=max(town.on_since, now - CATCH_UP)).order_by('delivered_at'))
        known = set(RewardOccasion.objects.filter(cycle__town=town.town, counted_at__gte=now - CATCH_UP - timedelta(days=1))
                    .values_list('key', flat=True))
        for o in rows:
            if _key(o) not in known or (part2() and o.multi_checkout_id):
                delivered_soon(o.pk)
        if part2():
            _monthly_levels(town, now)
    # A bigger order that was fully refunded: its own reward goes, also when another shop's food in that payment was fine.
    for r in (BuyerReward.objects.filter(kind='order', status='active', source_order__refund__status__in=('approved', 'processed'))
              .select_related('source_order__refund')):
        if _refunded(r.source_order):
            _take_back(r.pk, r.source_order)
    # A first-order reward from a non-Model A order that was then fully refunded goes back too.
    for r in (BuyerReward.objects.filter(kind='first', occasion__isnull=True, status='active',
                                         source_order__refund__status__in=('approved', 'processed'))
              .select_related('source_order__refund')):
        if _refunded(r.source_order):
            _take_back(r.pk, r.source_order)
    from . import birthdays, invites
    invites.catch_up_any(now - CATCH_UP)
    invites.give_waiting(now)
    birthdays.run(now)
    for oc in (RewardOccasion.objects.filter(removed_at__isnull=True, order__refund__status__in=('approved', 'processed'))
               .select_related('order__refund', 'order__vendor', 'order__pricing_breakdown', 'cycle')):
        if _refunded(oc.order):
            _remove(oc, now)
    with transaction.atomic():
        for r in BuyerReward.objects.select_for_update().filter(status='active', expires_at__lte=now):
            r.status = 'expired'
            r.save(update_fields=['status'])
            _log(r, 'expired')


def _monthly_levels(town, now):
    """Silver and Gold buyers get the month's coupon without waiting for their next order."""
    plan = plan_now()
    last = {}                  # the buyer's latest counted payment, in any town
    for oc in (RewardOccasion.objects.filter(removed_at__isnull=True, counted_at__gt=now - timedelta(days=plan.level_days))
               .exclude(cycle__buyer__rewards__in=BuyerReward.objects.filter(month=_month(now)).exclude(status='reversed'))
               .select_related('cycle__buyer', 'order').order_by('counted_at')):
        last[oc.cycle.buyer_id] = (last.get(oc.cycle.buyer_id, (0,))[0] + 1, oc)
    for n, oc in last.values():
        if n < min(plan.silver_at, plan.gold_at) or oc.cycle.town != town.town or not enabled(oc.cycle.buyer):
            continue
        with transaction.atomic():
            locked = town_row(town.town, lock=True)
            made = _give(locked, oc, plan, _level_coupon(oc.cycle.buyer, plan, now), oc.order, now)
            _told(made)


def _take_back(reward_id, order):
    with transaction.atomic():
        r = BuyerReward.objects.select_for_update().get(pk=reward_id)
        if r.status == 'active':
            r.status = 'reversed'
            r.save(update_fields=['status'])
            _log(r, 'reversed', order, 'The order was fully refunded.')


def _remove(occasion, now):
    """A fully refunded order no longer counts. Unused rewards it gave are taken back; used ones are never charged."""
    from orders.models import Order
    with transaction.atomic():
        town_row(occasion.cycle.town, lock=True)
        occasion = RewardOccasion.objects.select_for_update().get(pk=occasion.pk)
        order = occasion.order
        if order.multi_checkout_id:
            others = (Order.objects.filter(multi_checkout_id=order.multi_checkout_id).exclude(pk=order.pk)
                      .select_related('buyer', 'vendor', 'pricing_breakdown', 'refund'))
            still = next((o for o in others if counts(o)), None)
            if still:                                # another shop's food in the same payment was delivered
                occasion.order = still
                occasion.save(update_fields=['order'])
                return
        from . import invites
        invites.order_refunded(occasion)
        occasion.removed_at = now
        occasion.save(update_fields=['removed_at'])
        cycle = occasion.cycle
        done = cycle.occasions.filter(removed_at__isnull=True).count()
        for r in BuyerReward.objects.select_for_update().filter(cycle=cycle, status='active'):
            if (r.kind == 'repeat' and r.milestone > done) or (r.kind not in ('repeat', 'invited', 'birthday') and r.occasion_id == occasion.pk):
                if r.kind in ('silver', 'gold') and r.kind == level(cycle.buyer, plan_now(), now)[1]:
                    continue                     # still at that level without this order
                _take_back(r.pk, order)


# ── What the buyer sees ───────────────────────────────────────────────────
def reward_json(r, now):
    state = 'expired' if r.status == 'active' and r.expires_at <= now else r.status
    return {'code': r.code, 'kind': r.kind, 'milestone': r.milestone, 'amount': str(r.amount), 'min_order': str(r.min_order), 'town': r.town,
            'state': state, 'issued_at': r.issued_at.isoformat(), 'expires_at': r.expires_at.isoformat(),
            'used_at': r.used_at and r.used_at.isoformat(), 'used_order': r.used_order.order_number if r.used_order_id else None}


def _part2_json(buyer, plan, now):
    n, name = level(buyer, plan, now)
    return {'order_steps': [{'min': s['min'], 'amount': str(s['amount'])} for s in plan.order_steps] if plan.order_cap > 0 else [],
            'order_cap': str(plan.order_cap),
            'level': {'name': name, 'count': n, 'days': plan.level_days, 'silver_at': plan.silver_at, 'silver_amount': str(plan.silver_amount),
                      'gold_at': plan.gold_at, 'gold_amount': str(plan.gold_amount)} if plan.silver_amount > 0 or plan.gold_amount > 0 else None}


def for_buyer(buyer, town):
    now = timezone.now()
    if not enabled(buyer):
        return {'enabled': False}
    rows = [reward_json(r, now) for r in BuyerReward.objects.filter(buyer=buyer).select_related('used_order')[:100]]
    row, progress = town_row(town), None
    if row and row.is_on:
        plan = plan_now()
        cycle = RewardCycle.objects.filter(buyer=buyer, town=row.town, starts_at__lte=now, ends_at__gt=now).first()
        done = cycle.occasions.filter(removed_at__isnull=True).count() if cycle else 0
        steps = cycle.milestones if cycle else plan.milestones
        have = set(cycle.rewards.filter(kind='repeat').exclude(status='reversed').values_list('milestone', flat=True)) if cycle else set()
        progress = {'town': row.town, 'done': done, 'ends_at': cycle and cycle.ends_at.isoformat(), 'cycle_days': plan.cycle_days,
                    'steps': [{'at': m['at'], 'amount': str(m['amount']), 'got': m['at'] in have} for m in steps],
                    'first_amount': str(plan.first_amount), 'min_order': str(plan.min_order), 'valid_days': plan.valid_days,
                    **(_part2_json(buyer, plan, now) if part2() else {}),
                    'budget_over': budget(row, now)['left'] < min((Decimal(str(m['amount'])) for m in steps), default=D0)}
    from . import birthdays, invites
    invite = invites.for_buyer(buyer, now)     # founder, 30 Dec 2026: the invite shows for every buyer, town or not
    return {'enabled': bool(progress or rows or invite), 'birthday': birthdays.for_buyer(buyer) if progress else None, 'invite': invite,
            'progress': progress, 'ready': sorted((r for r in rows if r['state'] == 'active'), key=lambda r: r['expires_at']),
            'past': [r for r in rows if r['state'] != 'active']}
