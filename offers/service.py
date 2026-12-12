"""Coupon rules in one place: eligibility, discount, claim, redeem, reverse."""
import secrets
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import CouponClaim, CouponRedemption, RestaurantCoupon

QR_PREFIX = 'UNIVERIN:CPN:'
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'   # no 0/O, 1/I
PAISA = Decimal('0.01')
APPROVAL_KEY = 'coupon_policy'


class CouponError(Exception):
    pass


def policy():
    """Super Admin settings (admin website → Settings).
    Founder, 12 Dec 2026: no approval needed (coupons go live at once; the Super
    Admin can still suspend any coupon); restaurants pay for their own coupons."""
    from adminpanel.models import AdminSetting
    s = AdminSetting.objects.filter(key=APPROVAL_KEY).first()
    v = s.value if s else {}
    return {'approval_required': v.get('approval_required', False),
            'max_percent': Decimal(str(v.get('max_percent', 50))),
            'max_flat': Decimal(str(v.get('max_flat', 500)))}


def money(v):
    return Decimal(v).quantize(PAISA, rounding=ROUND_HALF_UP)


def parse_amount(raw, field='Amount'):
    try:
        v = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        raise CouponError(f'{field}: enter a number.')
    if v < 0 or v > Decimal('1000000'):
        raise CouponError(f'{field} is out of range.')
    return money(v)


def is_live(c, at=None):
    at = at or timezone.now()
    return c.status == 'active' and c.starts_at <= at < c.ends_at


def in_time_window(c, at=None):
    local = timezone.localtime(at or timezone.now())
    if c.days and local.weekday() not in c.days:
        return False
    if c.start_time and c.end_time:
        t = local.time()
        if c.start_time <= c.end_time:
            return c.start_time <= t < c.end_time
        return t >= c.start_time or t < c.end_time
    return True


def used_count(c):
    return CouponRedemption.objects.filter(coupon=c, reversed_at__isnull=True).count()


def remaining(c):
    return None if c.total_quantity is None else max(0, c.total_quantity - used_count(c))


def buyer_uses(c, buyer):
    return CouponRedemption.objects.filter(coupon=c, buyer=buyer, reversed_at__isnull=True).count()


def is_first_time(c, buyer):
    from orders.models import Order
    if Order.objects.filter(buyer=buyer, vendor=c.vendor, status='delivered').exists():
        return False
    return not CouponRedemption.objects.filter(vendor=c.vendor, buyer=buyer, reversed_at__isnull=True).exists()


def discount_for(c, bill):
    if bill < c.min_bill:
        raise CouponError(f'This coupon needs a bill of at least ₹{c.min_bill:.0f}.')
    if c.discount_type == 'percent':
        d = bill * c.discount_value / Decimal('100')
        if c.max_discount:
            d = min(d, c.max_discount)
    else:
        d = c.discount_value
    return money(min(d, bill))


def split_funding(c, discount):
    if c.funding == 'univerin':
        return Decimal('0.00'), discount
    if c.funding == 'shared':
        uni = money(discount * c.univerin_share_pct / Decimal('100'))
        return discount - uni, uni
    return discount, Decimal('0.00')


def _new_code(n=8):
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(n))


def claim(coupon, buyer):
    """Save a coupon for a buyer; returns the active claim (existing one if any)."""
    if not is_live(coupon):
        raise CouponError('This offer is not available right now.')
    existing = CouponClaim.objects.filter(coupon=coupon, buyer=buyer, status='active').first()
    if existing:
        return existing
    if buyer_uses(coupon, buyer) >= coupon.per_customer_limit:
        raise CouponError('You have already used this offer the maximum number of times.')
    if coupon.first_time_only and not is_first_time(coupon, buyer):
        raise CouponError('This offer is for first-time customers of this restaurant.')
    left = remaining(coupon)
    if left is not None and left <= 0:
        raise CouponError('This offer is fully used up.')
    for _ in range(5):
        try:
            with transaction.atomic():
                return CouponClaim.objects.create(coupon=coupon, buyer=buyer, token=secrets.token_urlsafe(24),
                                                  short_code=_new_code())
        except IntegrityError:
            continue
    raise CouponError('Please try again.')


def find_claim(vendor, raw):
    """Look up a scanned QR (UNIVERIN:CPN:<token>) or a typed short code, for THIS restaurant only."""
    raw = (raw or '').strip()
    if not raw:
        raise CouponError('Scan the QR code or type the coupon code.')
    q = CouponClaim.objects.select_related('coupon', 'buyer')
    if raw.upper().startswith(QR_PREFIX):
        cl = q.filter(token=raw[len(QR_PREFIX):]).first()
    else:
        cl = q.filter(short_code=raw.upper().replace(' ', '').replace('-', '')).first()
    if not cl:
        raise CouponError('Coupon not found. Check the code.')
    if cl.coupon.vendor_id != vendor.id:
        raise CouponError('This coupon belongs to another restaurant.')
    return cl


def check(cl, bill, at=None):
    """All redemption checks; returns the discount or raises CouponError."""
    c = cl.coupon
    if cl.status == 'redeemed':
        raise CouponError('This coupon was already used.')
    if cl.status != 'active':
        raise CouponError('This coupon is cancelled.')
    if c.status != 'active':
        raise CouponError('This offer is paused or no longer valid.')
    now = at or timezone.now()
    if now < c.starts_at:
        raise CouponError('This offer has not started yet.')
    if now >= c.ends_at:
        raise CouponError('This offer has expired.')
    if not in_time_window(c, now):
        raise CouponError('This offer is not valid at this day or time.')
    if c.channel == 'online':
        raise CouponError('This offer is for online orders only.')
    if buyer_uses(c, cl.buyer) >= c.per_customer_limit:
        raise CouponError('This customer has already used this offer the maximum number of times.')
    left = remaining(c)
    if left is not None and left <= 0:
        raise CouponError('This offer is fully used up.')
    if c.first_time_only and not is_first_time(c, cl.buyer):
        raise CouponError('This offer is only for first-time customers.')
    return discount_for(c, bill)


def redeem(vendor, staff_user, raw, bill, request_id):
    """Record a dine-in redemption once. A repeated request_id returns the same redemption."""
    if not request_id or len(request_id) > 64:
        raise CouponError('Missing request id.')
    done = CouponRedemption.objects.filter(request_id=request_id).select_related('coupon').first()
    if done:
        if done.vendor_id != vendor.id:
            raise CouponError('Coupon not found. Check the code.')
        return done, False
    with transaction.atomic():
        cl = find_claim(vendor, raw)
        cl = CouponClaim.objects.select_for_update().select_related('coupon', 'buyer').get(pk=cl.pk)
        RestaurantCoupon.objects.select_for_update().get(pk=cl.coupon_id)   # serialise quantity checks
        discount = check(cl, bill)
        rest, uni = split_funding(cl.coupon, discount)
        try:
            r = CouponRedemption.objects.create(
                claim=cl, coupon=cl.coupon, vendor=vendor, buyer=cl.buyer, channel='dine_in', bill_amount=bill,
                discount_amount=discount, restaurant_funded=rest, univerin_funded=uni,
                redeemed_by=staff_user, request_id=request_id)
        except IntegrityError:
            return CouponRedemption.objects.get(request_id=request_id), False
        cl.status = 'redeemed'
        cl.save(update_fields=['status'])
    return r, True


def reverse(redemption, by_name, reason):
    if redemption.reversed_at:
        raise CouponError('Already reversed.')
    if len((reason or '').strip()) < 5:
        raise CouponError('Write a reason (at least 5 characters).')
    with transaction.atomic():
        r = CouponRedemption.objects.select_for_update().get(pk=redemption.pk)
        if r.reversed_at:
            raise CouponError('Already reversed.')
        r.reversed_at, r.reversed_by, r.reverse_reason = timezone.now(), by_name[:120], reason.strip()[:300]
        r.save(update_fields=['reversed_at', 'reversed_by', 'reverse_reason'])
        cl = CouponClaim.objects.select_for_update().get(pk=r.claim_id)
        # The buyer can use the coupon again if the offer still allows it.
        if cl.status == 'redeemed':
            cl.status = 'active'
            cl.save(update_fields=['status'])
    return r
