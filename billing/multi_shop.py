"""Multi-shop cart, step 1: the price check for many shops (founder, 17 Dec 2026).

Each shop is priced by the same checkout_v2 as a single-shop order, so Model A/B,
the delivery bands, free delivery (checked on that shop's own food value) and
offers are exactly the same. checkout_v2 adds the platform fee to every bill;
here it is taken out of each shop's part and charged once for the whole payment.

Nothing is saved and no payment is made here. Off unless MULTI_SHOP_CART_ENABLED
(or the buyer's phone is in MULTI_SHOP_TEST_PHONES) and the new billing is on.
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError

from .checkout import checkout_v2
from .config import billing_v2_enabled
from .engine import NotServiceable

ZERO = Decimal('0.00')
PRICE_ERRORS = (ValueError, TypeError, ArithmeticError, ValidationError)


class MultiShopError(ValueError):
    """The request itself is wrong (not a problem with one shop)."""


def multi_shop_enabled(user=None):
    if not billing_v2_enabled(user):
        return False
    if getattr(settings, 'MULTI_SHOP_CART_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', None) if user is not None else None
    return bool(phone) and phone in getattr(settings, 'MULTI_SHOP_TEST_PHONES', ())


def max_shops():
    return getattr(settings, 'MULTI_SHOP_MAX_SHOPS', 3)


def _text(exc):
    return ' '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)


def without_platform_fee(result):
    """One shop's part: the same checkout result with the platform fee taken out.

    Returns (part, platform fee, platform GST). Every total that included the fee
    is lowered too, so the saved breakdown of a shop's order still adds up.
    """
    bill = dict(result['billing'])
    fee, gst = Decimal(bill['platform_fee']), Decimal(bill['platform_gst'])
    bill['platform_fee'] = bill['platform_gst'] = str(ZERO)
    bill['customer_total'] = str(Decimal(bill['customer_total']) - fee - gst)
    bill['univerin_revenue'] = str(Decimal(bill['univerin_revenue']) - fee)
    bill['gst_liability'] = str(Decimal(bill['gst_liability']) - gst)
    total = Decimal(bill['customer_total'])
    return dict(result, billing=bill, platform_fee=ZERO, platform_fee_with_gst=ZERO,
                total=total, total_before_rounding=total, amount_paise=int(total * 100)), fee, gst


class _OfferUses:
    """UNIVERIN offers already used by earlier shops in this same checkout.

    Those uses are not saved yet, so the normal per-buyer limit and budget checks
    cannot see them.
    """
    def __init__(self, buyer):
        self.buyer, self.used = buyer, {}

    def allows(self, coupon):
        if not coupon or coupon['paid_by'] != 'univerin' or coupon['id'] not in self.used:
            return True
        if coupon.get('reward'):
            return False                 # one reward is for one shop's order
        from offers import univerin
        offer = univerin.find(coupon['code'])
        count, spent = self.used[coupon['id']]
        return (offer is not None
                and univerin.buyer_uses(offer, self.buyer) + count < offer.per_buyer_limit
                and spent + Decimal(coupon['univerin_funded']) <= univerin.left(offer))

    def add(self, coupon):
        if coupon and coupon['paid_by'] == 'univerin':
            count, spent = self.used.get(coupon['id'], (0, ZERO))
            self.used[coupon['id']] = (count + 1, spent + Decimal(coupon['univerin_funded']))


def _price_shop(vendor, shop, latitude, longitude, buyer, offer_uses):
    """(checkout result, coupon error). 'auto' or no code = the best offer, '' = none."""
    args = (vendor, shop.get('items'), latitude, longitude)
    plain = checkout_v2(*args, buyer=buyer)
    from offers.online import best
    food, wanted = plain['billing']['food_value'], shop.get('coupon_code')
    if wanted in (None, 'auto'):
        # Best offer of all, then the restaurant's own (if UNIVERIN's is already used by another shop here).
        codes = [best(vendor, buyer, food, plain['items']), best(vendor, buyer, food)]
    else:
        codes = [str(wanted).strip()]
    error = None
    for code in dict.fromkeys(c for c in codes if c):
        try:
            result = checkout_v2(*args, buyer=buyer, coupon_code=code)
        except PRICE_ERRORS as exc:
            error = _text(exc)
            continue
        if offer_uses.allows(result['billing']['coupon']):
            offer_uses.add(result['billing']['coupon'])
            return result, None
        error = 'This offer is already used for another shop in this cart.'
    return plain, (error if wanted not in (None, 'auto') else None)


def price_shops(shops, latitude, longitude, buyer):
    """Check and price every shop.

    `shops` is [{vendor_id, items, coupon_code?}]. Every problem is reported with
    its shop, so the app can show which one to remove. There is a total only when
    every shop is fine: a shop is never dropped silently.
    """
    from vendors.hours import closed_message, status as shop_status
    from vendors.models import Vendor

    if not isinstance(shops, list) or not all(isinstance(s, dict) for s in shops):
        raise MultiShopError('Invalid list of shops.')
    if len(shops) < 2:
        raise MultiShopError('Add food from at least 2 shops, or use the normal checkout.')
    if len(shops) > max_shops():
        raise MultiShopError(f'You can order from at most {max_shops()} shops in one payment.')
    ids = [str(s.get('vendor_id')).strip().lower() for s in shops]
    if len(set(ids)) != len(ids):
        raise MultiShopError('The same shop is in the list twice.')

    parts, fees, offer_uses = [], [], _OfferUses(buyer)
    for shop, vendor_id in zip(shops, ids):
        part = {'vendor_id': vendor_id, 'vendor': None, 'problem': None, 'error': None,
                'coupon_error': None, 'checkout': None}
        parts.append(part)
        try:
            vendor = Vendor.objects.get(id=vendor_id, status='approved')
        except (Vendor.DoesNotExist, *PRICE_ERRORS):
            part.update(problem='not_found', error='Shop not found or not approved')
            continue
        part['vendor'] = vendor
        # The same checks as the single-shop payment.
        if not vendor.bank_account_number or not vendor.bank_ifsc_code:
            part.update(problem='not_accepting', error='This shop is currently not accepting orders.')
            continue
        now = shop_status(vendor)
        if not now['open']:
            part.update(problem='closed', error=closed_message(now))
            continue
        try:
            result, part['coupon_error'] = _price_shop(vendor, shop, latitude, longitude, buyer, offer_uses)
        except NotServiceable as exc:
            part.update(problem='too_far', error=str(exc))
            continue
        except PRICE_ERRORS as exc:
            part.update(problem='items', error=_text(exc))
            continue
        part['checkout'], fee, gst = without_platform_fee(result)
        fees.append((fee, gst))

    out = {'ok': all(p['problem'] is None for p in parts), 'parts': parts,
           'platform_fee': None, 'platform_gst': None, 'total': None, 'amount_paise': None}
    if out['ok']:
        # Charged once. If admin rules give these shops different fees, the highest one applies.
        fee, gst = max(fees)
        total = sum((p['checkout']['total'] for p in parts), ZERO) + fee + gst
        out.update(platform_fee=fee, platform_gst=gst, total=total, amount_paise=int(total * 100))
    return out


# What the buyer may see. Commission and settlement stay between UNIVERIN and the shop.
BUYER_FIELDS = ('food_value', 'restaurant_discount', 'univerin_discount', 'restaurant_gst', 'distance_km',
                'free_delivery', 'customer_delivery_fee', 'delivery_gst', 'gst_rates', 'coupon')


def buyer_view(priced):
    """The price check as the buyer's app gets it."""
    shops = []
    for p in priced['parts']:
        bill = p['checkout'] and p['checkout']['billing']
        shops.append({
            'vendor_id': p['vendor_id'], 'shop_name': p['vendor'] and p['vendor'].shop_name,
            'ok': p['problem'] is None, 'problem': p['problem'], 'error': p['error'],
            'coupon_error': p['coupon_error'],
            'bill': bill and {k: bill[k] for k in BUYER_FIELDS},
            'shop_total': bill and bill['customer_total'],
        })
    money = lambda v: None if v is None else str(v)
    return {'ok': priced['ok'], 'shops': shops, 'platform_fee': money(priced['platform_fee']),
            'platform_gst': money(priced['platform_gst']), 'total': money(priced['total']),
            'amount_paise': priced['amount_paise']}
