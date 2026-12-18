"""Food-ready time, distances and estimated delivery time (founder, 13 Dec 2026).

ETA = when the food leaves the shop (the later of "food ready" and "partner reaches
the shop") + the ride from shop to customer. Small-town ride speed is about 20 km/h
(3 minutes a km), plus a few minutes to hand over. Shown as an estimate only.
"""
from datetime import timedelta

from django.utils import timezone

DEFAULT_PREP = 10
MIN_PER_KM = 3
HANDOVER_MIN = 3
ACTIVE = ('accepted', 'preparing', 'dispatched')


def _km(lat1, lng1, lat2, lng2):
    if None in (lat1, lng1, lat2, lng2):
        return None
    from vendors.serializers import calculate_distance
    try:
        return round(float(calculate_distance(float(lat1), float(lng1), float(lat2), float(lng2))), 1)
    except (TypeError, ValueError):
        return None


def shop_to_buyer_km(order):
    v = order.vendor
    return _km(v.latitude, v.longitude, order.delivery_latitude, order.delivery_longitude)


def partner_location(user):
    dp = getattr(user, 'delivery_partner', None) if user is not None else None
    if dp is None:
        return None, None
    return dp.current_latitude, dp.current_longitude


def partner_to_shop_km(order, user=None):
    lat, lng = partner_location(user or order.delivery_partner)
    return _km(lat, lng, order.vendor.latitude, order.vendor.longitude)


def ready_at(order):
    if order.ready_at:
        return order.ready_at
    start = order.accepted_at or order.created_at
    return start + timedelta(minutes=DEFAULT_PREP if order.prep_minutes is None else order.prep_minutes)


def suggested_prep(order):
    """The slowest item decides. None when no item has a preparation time set."""
    times = [i.product.prep_minutes for i in order.items.all() if i.product_id and i.product.prep_minutes is not None]
    return max(times) if times else None


def minutes_until(when, now=None):
    now = now or timezone.now()
    return max(0, int(round((when - now).total_seconds() / 60)))


def estimate(order, now=None):
    """{'eta_at', 'eta_minutes', 'ready_at', 'ready_in_minutes'} or None when not on the way yet."""
    now = now or timezone.now()
    if order.status not in ACTIVE:
        return None
    ride = shop_to_buyer_km(order)
    ride_min = (ride or 2) * MIN_PER_KM
    from .batching import shared_ride
    shared = shared_ride(order, now)      # the partner also carries another order
    if order.status == 'dispatched' or order.dp_status in ('picked_up', 'arrived_at_buyer'):
        lat, lng = partner_location(order.delivery_partner)
        left = _km(lat, lng, order.delivery_latitude, order.delivery_longitude)
        eta = now + timedelta(minutes=(left if left is not None else ride or 2) * MIN_PER_KM + HANDOVER_MIN)
        ready = None
    else:
        ready = ready_at(order)
        leave = max(ready, now)
        if order.delivery_partner_id:
            to_shop = partner_to_shop_km(order)
            if to_shop is not None:
                leave = max(leave, now + timedelta(minutes=to_shop * MIN_PER_KM))
        eta = leave + timedelta(minutes=ride_min + HANDOVER_MIN)
    if shared:
        eta = now + timedelta(minutes=shared[0])
    return {'stops_before': shared[1] if shared else 0,
            'eta_at': eta.isoformat(), 'eta_minutes': minutes_until(eta, now),
            'ready_at': ready and ready.isoformat(), 'ready_in_minutes': ready and minutes_until(ready, now)}


def route_for_partner(order, user):
    """Distances and ready time shown to a delivery partner."""
    ready = ready_at(order) if order.status in ('accepted', 'preparing') else None
    lat, lng = partner_location(user)
    return {'to_shop_km': partner_to_shop_km(order, user), 'shop_to_buyer_km': shop_to_buyer_km(order),
            # After pickup the app shows this: how far the partner still has to go.
            'to_customer_km': _km(lat, lng, order.delivery_latitude, order.delivery_longitude),
            'ready_in_minutes': ready and minutes_until(ready)}
