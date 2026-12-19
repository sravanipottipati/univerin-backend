"""Restaurant coupons on online orders (founder's addendum A, 12 Dec 2026).

Works through the new billing engine, where a restaurant-funded discount
lowers the food value (commission and GST are then on the discounted value) and
a UNIVERIN-funded discount is UNIVERIN's cost. The coupon is checked when the
bill is worked out and recorded against the order when the order is created;
if the order is cancelled or rejected, the use is released.
"""
import secrets
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import CouponClaim, CouponRedemption, RestaurantCoupon
from .service import (CouponError, _new_code, buyer_uses, discount_for, in_time_window, is_first_time, is_live,
                      money, remaining, split_funding)


def online_coupons(vendor, buyer):
    """Live coupons this buyer may use on an online order at this restaurant."""
    now = timezone.now()
    out = []
    for c in RestaurantCoupon.objects.filter(vendor=vendor, status='active', channel__in=('online', 'both'),
                                             starts_at__lte=now, ends_at__gt=now):
        if not in_time_window(c, now):
            continue
        if buyer is not None and buyer_uses(c, buyer) >= c.per_customer_limit:
            continue
        left = remaining(c)
        if left is not None and left <= 0:
            continue
        if c.first_time_only and buyer is not None and not is_first_time(c, buyer):
            continue
        out.append(c)
    return out


def resolve(vendor, buyer, code, food_value):
    """Check a coupon code for this order; returns (coupon, restaurant_funded, univerin_funded)."""
    code = (code or '').strip().upper().replace(' ', '')
    c = RestaurantCoupon.objects.filter(code=code).first()
    if not c or c.vendor_id != vendor.id:
        raise CouponError('This coupon is not valid at this restaurant.')
    if c.channel == 'dine_in':
        raise CouponError('This coupon is for dining in at the restaurant only.')
    if not is_live(c):
        raise CouponError('This coupon has expired or is paused.')
    if not in_time_window(c):
        raise CouponError('This coupon is not valid at this time.')
    if buyer is not None and buyer_uses(c, buyer) >= c.per_customer_limit:
        raise CouponError('You have already used this coupon.')
    left = remaining(c)
    if left is not None and left <= 0:
        raise CouponError('This coupon is fully used up.')
    if c.first_time_only and buyer is not None and not is_first_time(c, buyer):
        raise CouponError('This coupon is for first-time customers of this restaurant.')
    discount = discount_for(c, money(food_value))
    rest, uni = split_funding(c, discount)
    return c, rest, uni


def best(vendor, buyer, food_value, items=None):
    """Code of the offer giving the biggest discount right now, or None.
    One offer per order: the restaurant's or UNIVERIN's. On a tie, the restaurant's."""
    top = None
    for c in online_coupons(vendor, buyer):
        try:
            d = discount_for(c, money(food_value))
        except CouponError:
            continue
        if d > 0 and (top is None or d > top[1]):
            top = (c, d)
    if items:
        from . import univerin
        ours = univerin.best(vendor, buyer, food_value, items)
        if ours and (top is None or ours[1] > top[1]):
            top = ours
        # On a tie the offer is used and the buyer keeps the reward for later.
        from . import rewards
        mine = rewards.usable(vendor, buyer, food_value)
        if mine and (top is None or mine[0].amount > top[1]):
            top = (mine[0], mine[0].amount)
    return top[0].code if top else None


def record_for_order(order, info):
    """Save the coupon use for a new order (once). The buyer already saw and
    accepted this price, so it is recorded even if the last coupon went meanwhile."""
    if info.get('reward'):
        from . import rewards
        rewards.record_for_order(order, info)
        return
    if info.get('paid_by') == 'univerin':
        from . import univerin
        univerin.record_for_order(order, info)
        return
    if CouponRedemption.objects.filter(order=order, reversed_at__isnull=True).exists():
        return
    c = RestaurantCoupon.objects.filter(id=info.get('id')).first()
    if not c:
        return
    with transaction.atomic():
        cl = CouponClaim.objects.create(coupon=c, buyer=order.buyer, token=secrets.token_urlsafe(24),
                                        short_code=_new_code(10), status='redeemed')
        rest, uni = Decimal(info['restaurant_funded']), Decimal(info['univerin_funded'])
        CouponRedemption.objects.create(
            claim=cl, coupon=c, vendor=order.vendor, buyer=order.buyer, channel='online', order=order,
            bill_amount=Decimal(info['food_value']), discount_amount=rest + uni, restaurant_funded=rest,
            univerin_funded=uni, redeemed_by=order.buyer, request_id=f'order-{order.id}')


def release_for_order(order, reason='Order cancelled'):
    """Order cancelled or rejected: the coupon use no longer counts."""
    from . import rewards, univerin
    univerin.release_for_order(order, reason)
    rewards.release_for_order(order, reason)
    for r in CouponRedemption.objects.filter(order=order, reversed_at__isnull=True):
        r.reversed_at, r.reversed_by, r.reverse_reason = timezone.now(), 'System', reason
        r.save(update_fields=['reversed_at', 'reversed_by', 'reverse_reason'])
