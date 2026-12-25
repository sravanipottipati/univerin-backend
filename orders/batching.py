"""One partner, up to three orders (sir, 18 Dec 2026).

Point 5: a partner already on the way is offered another order that is almost ready
on the same route. Point 6: when nobody takes an order for a few minutes, busy
partners see it too, even on another route.

Nothing here runs unless MULTI_DELIVERY_ENABLED is on (or the partner's phone is in
MULTI_DELIVERY_TEST_PHONES), and only for app versions that can show many orders.
The food already promised is protected: no customer waits more than
MULTI_DELIVERY_MAX_DELAY_MIN longer because of an added order.
"""
from datetime import timedelta
from itertools import permutations

from django.conf import settings
from django.utils import timezone

from delivery_partner.geo_utils import haversine_km
from .eta import HANDOVER_MIN, MIN_PER_KM, minutes_until, ready_at

ACTIVE = ('accepted', 'arrived_at_shop', 'picked_up', 'arrived_at_buyer')
UNKNOWN_KM = 2.0        # when a shop or customer has no map point
MAX_WAIT_MIN = 5        # "almost ready": the partner waits at most this long for the added food
RADIUS_KM = 5           # same as the normal offers
FRESH_MIN = 5           # the partner's location must be this recent
BUSY_OFFER_SECONDS = 60  # a rider needs longer than 30 seconds to stop and look


def setting(name):
    return getattr(settings, f'MULTI_DELIVERY_{name}')


def is_on():
    return bool(setting('ENABLED') or setting('TEST_PHONES'))


def enabled(user):
    return bool(setting('ENABLED') or (user is not None and user.phone_number in setting('TEST_PHONES')))


def max_orders():
    return max(1, min(3, setting('MAX')))


def active_orders(user):
    from .models import Order
    return list(Order.objects.filter(delivery_partner=user, dp_status__in=ACTIVE)
                .exclude(status__in=('cancelled', 'rejected', 'delivered'))
                .select_related('vendor', 'buyer').order_by('created_at'))


def _point(lat, lng):
    return None if lat is None or lng is None else (float(lat), float(lng))


def _km(a, b):
    if a is None or b is None:
        return UNKNOWN_KM
    try:
        return haversine_km(a[0], a[1], b[0], b[1])
    except (TypeError, ValueError):
        return UNKNOWN_KM


class Job:
    """One order as the route planner sees it."""
    def __init__(self, order, now):
        self.order, self.id = order, order.pk
        self.shop = _point(order.vendor.latitude, order.vendor.longitude)
        self.drop = _point(order.delivery_latitude, order.delivery_longitude)
        mine = order.delivery_partner_id is not None
        self.picked = mine and order.dp_status in ('picked_up', 'arrived_at_buyer')
        self.here = {'arrived_at_shop': 'pickup', 'arrived_at_buyer': 'drop'}.get(order.dp_status) if mine else None
        done = self.picked or order.food_ready_at is not None
        self.ready = 0 if done else minutes_until(ready_at(order), now)


class Plan:
    """The stops in one order, with the time and distance of each."""
    def __init__(self, start, stops):
        self.km, self.stops, self.delivered, self.wait = 0.0, [], {}, {}
        at, minutes, place = start, 0.0, None
        for job, kind in stops:
            to = job.shop if kind == 'pickup' else job.drop
            # The same shop, or the same customer of a multi-shop order, is one place.
            same_as = ('shop', job.order.vendor_id) if kind == 'pickup' else ('drop', to or job.id)
            same = same_as == place or job.here == kind
            leg = 0.0 if same else _km(at, to)
            minutes += leg * MIN_PER_KM
            self.km += leg
            if kind == 'pickup':
                self.wait[job.id] = max(0.0, job.ready - minutes)
                minutes = max(minutes, job.ready)
            else:
                minutes += HANDOVER_MIN
                self.delivered[job.id] = minutes
            self.stops.append({'job': job, 'kind': kind, 'km': leg, 'minutes': minutes, 'same_place': same_as == place})
            at, place = to or at, same_as
        self.minutes = minutes
        # Customers' waiting time counts most; the distance decides between equal plans.
        self.cost = sum(self.delivered.values()) + self.km / 2


def best_plan(start, jobs, latest=None):
    """The best order of stops. `latest`: {order id: minutes} that must not be passed."""
    stops = [(j, k) for j in jobs for k in (('drop',) if j.picked else ('pickup', 'drop'))]
    # A partner standing at a shop or at a customer finishes there first.
    here = [s for s in stops if s[0].here == s[1]]
    rest = [s for s in stops if s not in here]
    best = None
    for order in permutations(rest):
        seq = here + list(order)
        seen, fine = set(), True
        for job, kind in seq:
            if kind == 'pickup':
                seen.add(job.id)
            elif not job.picked and job.id not in seen:
                fine = False
                break
        if not fine:
            continue
        plan = Plan(start, seq)
        if latest and any(plan.delivered[i] > limit + 0.01 for i, limit in latest.items()):
            continue
        if best is None or plan.cost < best.cost - 0.001:
            best = plan
    return best


def location(dp):
    return _point(dp.current_latitude, dp.current_longitude)


def evaluate(dp, current, order, now=None, any_route=False):
    """What adding `order` means for this partner, or None when it should not be offered."""
    now = now or timezone.now()
    start = location(dp)
    if start is None or len(current) >= max_orders():
        return None
    jobs, new = [Job(o, now) for o in current], Job(order, now)
    if new.shop is None or new.drop is None:
        return None
    base = best_plan(start, jobs)
    delay = setting('MAX_DELAY_MIN')
    plan = best_plan(start, jobs + [new], {i: t + delay for i, t in base.delivered.items()})
    if plan is None:
        return None
    result = {'extra_km': round(max(0.0, plan.km - base.km), 1),
              'extra_minutes': int(round(max([plan.delivered[i] - t for i, t in base.delivered.items()] + [0])))}
    # As fast for the new customer as a partner who rides only for them, plus the same allowance.
    alone = max(new.ready, 5) + _km(new.shop, new.drop) * MIN_PER_KM + HANDOVER_MIN
    if (result['extra_km'] <= setting('MAX_EXTRA_KM') and plan.wait[new.id] <= MAX_WAIT_MIN
            and plan.delivered[new.id] <= alone + delay):
        return {'kind': 'same_route', **result}
    if any_route:
        near = [start] + [j.drop for j in jobs if j.drop] + [j.shop for j in jobs if j.shop and not j.picked]
        if min(_km(p, new.shop) for p in near) <= RADIUS_KM:
            return {'kind': 'any_route', **result}
    return None


def waited_long(order, now=None):
    since = order.accepted_at or order.created_at
    return (now or timezone.now()) - since >= timedelta(minutes=setting('ANY_ROUTE_AFTER_MIN'))


def busy_candidates(order, now=None):
    """Partners already on a delivery who could also take this order: [(dp, info)], best first."""
    if not is_on() or max_orders() < 2:
        return []
    from delivery_partner.models import DeliveryPartner
    from users.play_review_otp import is_restricted_review_account
    from .models import DeliveryOffer
    now = now or timezone.now()
    partners = (DeliveryPartner.objects.select_related('user')
                .filter(status='approved', is_online=True, carries_many=True, user__user_type='delivery_partner',
                        location_updated_at__gte=now - timedelta(minutes=FRESH_MIN),
                        user__deliveries__dp_status__in=ACTIVE).distinct())
    # Asked once is enough while riding; and never two questions at the same time.
    skip = set(DeliveryOffer.objects.filter(order=order).values_list('delivery_partner_id', flat=True))
    skip |= set(DeliveryOffer.objects.filter(status='pending', expires_at__gt=now).values_list('delivery_partner_id', flat=True))
    late, found = waited_long(order, now), []
    for dp in partners:
        if dp.user_id in skip or not enabled(dp.user) or is_restricted_review_account(dp.user.phone_number):
            continue
        from deposits.rules import can_take_orders      # security deposit: no new orders without it
        if not can_take_orders(dp.user):
            continue
        current = active_orders(dp.user)
        info = evaluate(dp, current, order, now, any_route=late) if current else None
        if info:
            found.append((dp, info))
    found.sort(key=lambda x: (x[1]['kind'] != 'same_route', x[1]['extra_km'], x[1]['extra_minutes'], str(x[0].id)))
    return found


def may_accept(dp, current, order, offer):
    """None when the partner may add this order, otherwise the reason."""
    if not enabled(dp.user) or not dp.carries_many:
        return 'Complete your current delivery before accepting another order'
    if len(current) >= max_orders():
        return f'You already have {len(current)} orders. Please finish one first.'
    if offer.kind != 'normal' or evaluate(dp, current, order, any_route=waited_long(order)):
        return None
    return 'This order is not on your way. Please finish your current delivery first.'


def plan_for(user, now=None):
    """(orders, plan) for everything this partner carries now."""
    now = now or timezone.now()
    orders = active_orders(user)
    if not orders:
        return [], None
    dp = getattr(user, 'delivery_partner', None)
    jobs = [Job(o, now) for o in orders]
    # More than the limit can only come from an admin; plan the first ones.
    return orders, best_plan(location(dp) if dp else None, jobs[:3])


def shared_ride(order, now=None):
    """For the customer: (minutes, deliveries before theirs), or None when the partner has only this order."""
    if not is_on() or not order.delivery_partner_id or order.dp_status not in ACTIVE:
        return None
    orders, plan = plan_for(order.delivery_partner, now)
    if len(orders) < 2 or order.pk not in plan.delivered:
        return None
    before = 0
    for stop in plan.stops:
        if stop['kind'] == 'drop':
            if stop['job'].id == order.pk:
                break
            before += 1
    return plan.delivered[order.pk], before


def stops_json(plan):
    out = []
    for s in plan.stops if plan else []:
        o, pickup = s['job'].order, s['kind'] == 'pickup'
        point = s['job'].shop if pickup else s['job'].drop
        out.append({
            'order_id': str(o.pk), 'order_number': o.order_number, 'kind': s['kind'],
            'title': o.vendor.shop_name if pickup else (o.buyer.full_name if o.buyer_id and not o.receiver_phone else ''),
            'address': o.vendor.address if pickup else o.delivery_address,
            'latitude': point and point[0], 'longitude': point and point[1],
            'km': round(s['km'], 1), 'minutes': int(round(s['minutes'])),
            'same_place': s['same_place'], 'here': s['job'].here == s['kind'],
            'ready_in_minutes': s['job'].ready if pickup else None,
        })
    return out
