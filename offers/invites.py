"""Buyer rewards, part 3: invite a friend (founder, 19 Dec 2026: ₹25 + ₹25, friend's food ₹199 or more).

A new buyer types a friend's code before the first UNIVERIN order is delivered. When an order of that
new buyer is delivered, paid and big enough, both get a reward. Switch: BUYER_REWARDS_PART3_ENABLED.
"""
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import rewards as rw
from .models import BuyerReward, Invite, InviteCode
from .service import CouponError

log = logging.getLogger(__name__)
SAME_PLACE_KM = 0.05                  # the friend's food went where the inviter's own food goes
GIVE_WITHIN = timedelta(days=90)      # an invite without budget is tried again this long


def on():
    return getattr(settings, 'BUYER_REWARDS_PART3_ENABLED', False)


def enabled(user):
    return on() and rw.enabled(user) and user.user_type == 'buyer' and rw.plan_now().invite_amount > 0


def code_for(buyer):
    row = InviteCode.objects.filter(buyer=buyer).first()
    while row is None:
        try:
            with transaction.atomic():
                row = InviteCode.objects.create(buyer=buyer, code=''.join(secrets.choice(rw.ALPHABET) for _ in range(7)))
        except IntegrityError:        # the same code, or the same buyer on two phones
            row = InviteCode.objects.filter(buyer=buyer).first()
    return row.code


def _no(reason, text):
    e = CouponError(text)
    e.reason = reason                 # the app shows it in the buyer's language
    return e


def has_ordered(buyer):
    from orders.models import Order
    return Order.objects.filter(buyer=buyer, status='delivered').exists()


def enter_code(buyer, code):
    code = ''.join(str(code or '').upper().split())
    if not enabled(buyer):
        raise _no('off', 'Invites are not open for you now.')
    if Invite.objects.filter(friend=buyer).exists():
        raise _no('already', "You have already used a friend's code.")
    if has_ordered(buyer):
        raise _no('not_new', "A friend's code is only for new customers, before the first order.")
    row = InviteCode.objects.select_related('buyer').filter(code=code).first() if code else None
    if row is None or not enabled(row.buyer) or not row.buyer.is_active:
        raise _no('wrong', 'This code is not right. Check it with your friend.')
    if row.buyer_id == buyer.pk:
        raise _no('own', 'You cannot use your own code.')
    if Invite.objects.filter(inviter=buyer, friend=row.buyer).exists():
        raise _no('circle', 'You invited this friend, so you cannot use their code.')
    try:
        with transaction.atomic():
            return Invite.objects.create(inviter=row.buyer, friend=buyer)
    except IntegrityError:
        raise _no('already', "You have already used a friend's code.")


def _why_check(invite, order):
    """A reason for an admin to look first, or ''. It is never rejected by itself: a family can share a house."""
    from orders.models import Order
    from vendors.serializers import calculate_distance
    if order.receiver_phone and order.receiver_phone == invite.inviter.phone_number:
        return "The order was for the inviter's own phone number."
    if order.delivery_latitude is None or order.delivery_longitude is None:
        return ''
    places = (Order.objects.filter(buyer=invite.inviter, status='delivered', delivery_latitude__isnull=False, delivery_longitude__isnull=False)
              .order_by('-created_at').values_list('delivery_latitude', 'delivery_longitude')[:30])
    near = any(calculate_distance(order.delivery_latitude, order.delivery_longitude, a, b) <= SAME_PLACE_KM for a, b in places)
    return 'Both buyers ordered to the same place.' if near else ''


def friend_ordered(town, occasion, plan, order, now):
    """Called with the town locked, when a counted order is delivered. Returns new rewards."""
    if not on() or plan.invite_amount <= 0:
        return []
    invite = Invite.objects.select_for_update(of=('self',)).select_related('inviter').filter(friend=order.buyer, status='waiting').first()
    if invite is None or order.pricing_breakdown.food_taxable_value < plan.invite_min:
        return []
    why = _why_check(invite, order)
    invite.status, invite.why = ('check', why) if why else ('due', '')
    invite.order, invite.occasion, invite.amount = order, occasion, plan.invite_amount
    invite.save()
    return _give(town, invite, plan, now) if invite.status == 'due' else []


def _given_this_month(inviter, now):
    return Invite.objects.filter(inviter=inviter, status='done', done_at__gte=rw.month_start(now)).count()


def _give(town, invite, plan, now):
    """Both rewards or none. Without budget, or over the inviter's month limit, it waits (status due)."""
    if rw.budget(town, now)['left'] < invite.amount * 2 or _given_this_month(invite.inviter, now) >= plan.invite_month_max:
        return []
    more = dict(occasion=invite.occasion, invite=invite)
    made = [rw.make(town, invite.friend, 'invited', invite.amount, plan, invite.order, now, cycle=invite.occasion.cycle if invite.occasion else None, **more),
            rw.make(town, invite.inviter, 'invite', invite.amount, plan, invite.order, now, **more)]
    invite.status, invite.done_at = 'done', now
    invite.save(update_fields=['status', 'done_at'])
    return made


def give_waiting(now=None):
    """From the worker, and after an admin approves."""
    if not on():
        return
    now = now or timezone.now()
    rows = Invite.objects.filter(status='due', order__isnull=False, created_at__gte=now - GIVE_WITHIN)
    for pk, cycle_town, shop_town in rows.values_list('pk', 'occasion__cycle__town', 'order__vendor__town'):
        town_name = cycle_town or shop_town            # no occasion: the friend's order was not on Model A
        try:
            with transaction.atomic():
                town = rw.town_row(town_name, lock=True)
                invite = Invite.objects.select_for_update().get(pk=pk)
                if town and invite.status == 'due' and not rw._refunded(invite.order):
                    rw._told(_give(town, invite, rw.plan_now(), now))
        except Exception:
            log.exception('Invite reward failed for %s', pk)


def order_refunded(occasion):
    """The friend's order was fully refunded. Nothing given yet: the next order can count. Given: unused rewards are taken back."""
    invite = Invite.objects.select_for_update().filter(occasion=occasion).first()
    if invite is None:
        return
    if invite.status in ('check', 'due'):
        invite.status, invite.order, invite.occasion, invite.why = 'waiting', None, None, ''
    elif invite.status == 'done':
        for pk in BuyerReward.objects.filter(invite=invite, status='active').values_list('pk', flat=True):
            rw._take_back(pk, invite.order)
        invite.status = 'cancelled'
    invite.save()


def tell_rejected(invite):
    try:
        from orders.views import create_notification
        for user in (invite.inviter, invite.friend):
            create_notification(user, 'reward', 'Invite reward not given', 'We could not give this invite reward. '
                                'If you think this is wrong, contact us from your profile.')
    except Exception:
        log.exception('Invite notification failed')


def for_buyer(buyer, now):
    if not enabled(buyer):
        return None
    plan, mine = rw.plan_now(), Invite.objects.filter(friend=buyer).first()
    sent = list(Invite.objects.filter(inviter=buyer).values_list('status', flat=True))
    return {'code': code_for(buyer), 'amount': str(plan.invite_amount), 'min': str(plan.invite_min), 'month_max': plan.invite_month_max,
            'joined': len(sent), 'rewarded': sent.count('done'), 'can_enter': mine is None and not has_ordered(buyer),
            'mine': mine and mine.status}



def friend_ordered_any(order, now):
    """The friend's order is from a restaurant that is not on Model A (founder, 30 Dec 2026: the referral is the
    same everywhere). It earns only the invite reward; nothing else counts. Safe to run again."""
    if not on() or not Invite.objects.filter(friend=order.buyer, status='waiting').exists():
        return []
    with transaction.atomic():
        town = rw.town_row(order.vendor.town, lock=True)
        if town is None or not town.is_on or town.on_since is None or order.delivered_at < town.on_since:
            return []
        return friend_ordered(town, None, rw.plan_now(), order, now)


def catch_up_any(since):
    """Every few minutes: a friend's delivered order that was missed at delivery, and full refunds of those
    invite-only orders (they have no counted occasion, so the usual refund path does not see them)."""
    from orders.models import Order
    waiting = Invite.objects.filter(status='waiting').values_list('friend_id', flat=True)
    no_first = BuyerReward.objects.filter(kind='first').exclude(status='reversed').values_list('buyer_id', flat=True)
    from django.db.models import Q
    for pk in (Order.objects.filter(Q(buyer_id__in=waiting) | ~Q(buyer_id__in=no_first), status='delivered', delivered_at__gte=since)
               .exclude(pricing_breakdown__pricing_model='A').values_list('pk', flat=True)[:200]):
        rw.on_delivered(pk)
    for invite in (Invite.objects.filter(occasion__isnull=True, order__isnull=False, status__in=('check', 'due', 'done'))
                   .select_related('order__refund')[:200]):
        if rw._refunded(invite.order):
            with transaction.atomic():
                inv = Invite.objects.select_for_update().get(pk=invite.pk)
                if inv.status in ('check', 'due'):
                    inv.status, inv.order, inv.why = 'waiting', None, ''
                else:
                    for pk in BuyerReward.objects.filter(invite=inv, status='active').values_list('pk', flat=True):
                        rw._take_back(pk, inv.order)
                    inv.status = 'cancelled'
                inv.save()
