"""'Why is my order late?' (founder, 25 Dec 2026): the app and website say what is happening, so buyers don't have to call.

Looks at the order's real times (accepted, food ready, partner assigned, picked up) and tells the buyer the one
thing that is holding it, in plain words: the restaurant has not accepted yet, the kitchen needs a few more
minutes, we are finding a partner, the partner is on the way to the restaurant, the partner drops another order
first, or it is just a few minutes late. Nothing is said while the order is on time.
Behind DELAY_INFO_ENABLED / DELAY_INFO_TEST_PHONES.
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .eta import HANDOVER_MIN, MIN_PER_KM, minutes_until, partner_to_shop_km, ready_at, shop_to_buyer_km

GRACE = 3           # minutes past the promise before we call it late
SHOP_WAIT = 4       # minutes before "the restaurant has not accepted yet"
RIDER_WAIT = 3      # minutes with ready food and no partner


def enabled_for(user):
    if getattr(settings, 'DELAY_INFO_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'DELAY_INFO_TEST_PHONES', ()))


def promised_at(order):
    """When the buyer could fairly expect the food: start + cooking + the ride."""
    start = order.scheduled_for or order.accepted_at or order.created_at
    if order.scheduled_for:
        return order.scheduled_for
    prep = order.prep_minutes or 20
    ride = (shop_to_buyer_km(order) or 2) * MIN_PER_KM
    return start + timedelta(minutes=prep + ride + HANDOVER_MIN)


def delay(order, now=None):
    """{'reason': code, 'minutes': n or None} when something is holding the order, else None."""
    now = now or timezone.now()
    if order.status in ('delivered', 'cancelled', 'rejected') or order.dp_status == 'delivered':
        return None
    if order.scheduled_for and now < order.scheduled_for - timedelta(minutes=45):
        return None                                           # a scheduled order is not late before its time
    if order.status == 'placed':
        waited = (now - order.created_at).total_seconds() / 60
        if waited >= SHOP_WAIT:
            from .auto_cancel import minutes_allowed
            left = max(0, int(minutes_allowed() - waited))
            return {'reason': 'waiting_shop', 'minutes': left}
        return None
    late = now > promised_at(order) + timedelta(minutes=GRACE)
    picked = order.status == 'dispatched' or order.dp_status in ('picked_up', 'arrived_at_buyer')
    if picked:
        from .batching import shared_ride
        shared = shared_ride(order, now)
        if shared and shared[1] > 0:
            return {'reason': 'other_drop', 'minutes': shared[0]}
        return {'reason': 'almost_there', 'minutes': None} if late else None
    ready = order.food_ready_at or ready_at(order)
    past_ready = now >= ready
    if order.dp_status == 'arrived_at_shop' and not order.food_ready_at and now > ready + timedelta(minutes=GRACE):
        return {'reason': 'kitchen_busy', 'minutes': 5}             # the partner is waiting at the shop for the food
    if not order.delivery_partner_id and order.dp_status in ('unassigned', 'offered'):
        if past_ready and (now - ready >= timedelta(minutes=RIDER_WAIT) or late):
            return {'reason': 'finding_rider', 'minutes': None}
        if not past_ready and late:
            return {'reason': 'kitchen_busy', 'minutes': max(3, minutes_until(ready, now))}
        return None
    if order.dp_status == 'accepted' and (late or now - ready >= timedelta(minutes=RIDER_WAIT)):
        km = partner_to_shop_km(order)
        return {'reason': 'rider_to_shop', 'minutes': max(1, round(km * MIN_PER_KM)) if km is not None else None}
    if late and order.dp_status == 'arrived_at_shop':
        return {'reason': 'kitchen_busy', 'minutes': 5}
    return None
