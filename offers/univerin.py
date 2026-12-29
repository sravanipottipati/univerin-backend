"""Offers paid by UNIVERIN (founder, 15 Dec 2026): the rules in one place.

The discount goes to the billing engine as `univerin_funded`, so it only lowers
what the buyer pays and what UNIVERIN keeps. Nothing here touches menu prices.
`items` are the checkout lines from billing/checkout.py: each has the product and
its line total at the price the buyer sees, before GST.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import UniverinOffer, UniverinOfferUse
from .service import CouponError, money

ZERO = Decimal('0.00')


def _key(text):
    return ' '.join((text or '').split()).lower()


def spent(offer):
    return offer.uses.filter(released_at__isnull=True).aggregate(t=Sum('discount'))['t'] or ZERO


def left(offer):
    return max(ZERO, offer.budget - spent(offer))


def used_up(offer, budget_left=None):
    """True when the money left cannot pay for another discount."""
    budget_left = left(offer) if budget_left is None else budget_left
    need = offer.discount_value if offer.discount_type == 'flat' else Decimal('1')
    return budget_left < need


def state(offer, budget_left=None, now=None):
    now = now or timezone.now()
    if offer.status != 'active':
        return offer.status
    if now >= offer.ends_at:
        return 'expired'
    if used_up(offer, budget_left):
        return 'used_up'
    return 'scheduled' if now < offer.starts_at else 'live'


def buyer_uses(offer, buyer):
    return offer.uses.filter(buyer=buyer, released_at__isnull=True).count()


def headline(offer):
    if offer.discount_type == 'percent':
        h = f'{offer.discount_value.normalize():f}% off'
        if offer.max_discount:
            h += f' up to \u20b9{offer.max_discount:.0f}'
    else:
        h = f'\u20b9{offer.discount_value:.0f} off'
    if offer.target == 'categories':
        h += ' on ' + ', '.join(offer.categories[:3]) + (' and more' if len(offer.categories) > 3 else '')
    elif offer.target == 'products':
        names = list(dict.fromkeys(offer.products.order_by('name').values_list('name', flat=True)[:4]))
        h += ' on ' + ', '.join(names[:3]) + (' and more' if len(names) > 3 else '')
    if offer.min_order:
        h += f' on orders above \u20b9{offer.min_order:.0f}'
    return h


def covers_shop(offer, vendor):
    if offer.model_a_only:
        from billing.choice import effective_model
        if effective_model(vendor) != 'A':
            return False
    if offer.target == 'towns':
        return _key(vendor.town) in {_key(t) for t in offer.towns}
    if offer.target == 'restaurants':
        return offer.vendors.filter(pk=vendor.pk).exists()
    if offer.target == 'categories':
        wanted = {_key(c) for c in offer.categories}
        return any(_key(c) in wanted for c in
                   vendor.products.filter(is_available=True, is_draft=False).values_list('category', flat=True).distinct())
    if offer.target == 'products':
        return offer.products.filter(vendor=vendor, is_available=True, is_draft=False).exists()
    return True


def eligible_value(offer, items):
    """Food value the discount is worked out on (only matching items for category/product offers)."""
    if offer.target == 'categories':
        wanted = {_key(c) for c in offer.categories}
        items = [i for i in items if _key(i['product'].category) in wanted]
    elif offer.target == 'products':
        ids = set(offer.products.values_list('pk', flat=True))
        items = [i for i in items if i['product'].pk in ids]
    return money(sum((Decimal(i['line_total']) for i in items), ZERO))


def amount_off(offer, value):
    if offer.discount_type == 'percent':
        d = value * offer.discount_value / Decimal('100')
        if offer.max_discount:
            d = min(d, offer.max_discount)
    else:
        d = offer.discount_value
    return money(min(d, value))


def has_ordered(buyer):
    """The buyer already has a UNIVERIN order that was not cancelled or rejected."""
    from orders.models import Order
    return Order.objects.filter(buyer=buyer).exclude(status__in=('cancelled', 'rejected')).exists()


def live_for(vendor, buyer):
    """Offers this buyer can still use at this restaurant now."""
    now = timezone.now()
    out = []
    for o in UniverinOffer.objects.filter(status='active', starts_at__lte=now, ends_at__gt=now):
        if not covers_shop(o, vendor) or used_up(o):
            continue
        if buyer is not None and buyer_uses(o, buyer) >= o.per_buyer_limit:
            continue
        if o.first_order_only and buyer is not None and has_ordered(buyer):
            continue
        out.append(o)
    return out


def find(code):
    code = (code or '').strip().upper().replace(' ', '')
    return UniverinOffer.objects.filter(code=code).first() if code else None


def check(offer, vendor, buyer, food_value, items):
    """The discount for this order, or CouponError with the reason."""
    s = state(offer)
    if s == 'used_up':
        raise CouponError('This offer is fully used up.')
    if s == 'scheduled':
        raise CouponError('This offer has not started yet.')
    if s != 'live':
        raise CouponError('This offer has ended or is paused.')
    if not covers_shop(offer, vendor):
        raise CouponError('This offer is not valid at this restaurant.')
    if buyer is not None and buyer_uses(offer, buyer) >= offer.per_buyer_limit:
        raise CouponError('You have already used this offer.')
    if offer.first_order_only and buyer is not None and has_ordered(buyer):
        raise CouponError('This offer is only for your first UNIVERIN order.')
    value = eligible_value(offer, items)
    if value <= 0:
        raise CouponError('This offer is not for the items in your cart.')
    if money(food_value) < offer.min_order:
        raise CouponError(f'This offer needs food worth at least \u20b9{offer.min_order:.0f} before GST.')
    discount = amount_off(offer, value)
    if discount > left(offer):
        raise CouponError('This offer is fully used up.')
    return discount


def best(vendor, buyer, food_value, items):
    """(offer, discount) giving the most money off now, or None."""
    top = None
    for o in live_for(vendor, buyer):
        try:
            d = check(o, vendor, buyer, food_value, items)
        except CouponError:
            continue
        if d > 0 and (top is None or d > top[1]):
            top = (o, d)
    return top


def record_for_order(order, info):
    """Save the use with a new order (once). The buyer already accepted this price,
    so it is recorded even if the budget ended while they were paying."""
    with transaction.atomic():
        offer = UniverinOffer.objects.select_for_update().filter(id=info.get('id')).first()
        if offer:
            UniverinOfferUse.objects.get_or_create(order=order, defaults={
                'offer': offer, 'buyer': order.buyer, 'food_value': Decimal(info['food_value']),
                'discount': Decimal(info['univerin_funded'])})


def release_for_order(order, reason='Order cancelled'):
    UniverinOfferUse.objects.filter(order=order, released_at__isnull=True).update(
        released_at=timezone.now(), release_reason=reason[:300])
