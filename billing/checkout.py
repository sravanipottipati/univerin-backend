"""Billing phase 1: connect the pricing engine to checkout.

Used only when BILLING_V2_ENABLED is on. Returns the same keys as the old
orders.checkout_pricing.calculate_checkout_total, plus `billing` (the full
breakdown as a dict) so the order can save it.

Menu prices: sellers enter prices before GST (founder decision, Dec 2026).
Products still marked "GST inclusive" are converted to the before-GST price
at the restaurant GST rate, so the customer pays the same food price as today.
"""
from decimal import Decimal

from vendors.serializers import calculate_distance

from .config import active_config, rules_from_config
from .engine import LineItem, PAISE, buyer_unit_price, calculate, money


def trusted_distance_km(vendor, latitude, longitude) -> Decimal:
    if (latitude is None or longitude is None
            or vendor.latitude is None or vendor.longitude is None):
        raise ValueError('Valid delivery coordinates are required.')
    buyer_lat, buyer_lng = float(latitude), float(longitude)
    if not (-90 <= buyer_lat <= 90 and -180 <= buyer_lng <= 180):
        raise ValueError('Delivery coordinates are out of range.')
    km = calculate_distance(buyer_lat, buyer_lng, float(vendor.latitude), float(vendor.longitude))
    return Decimal(str(km)).quantize(PAISE)


def before_gst_price(price, pricing_mode, gst_rate) -> Decimal:
    price = Decimal(str(price))
    if pricing_mode == 'inclusive':
        return money(price * Decimal('100') / (Decimal('100') + gst_rate))
    return money(price)


def checkout_v2(vendor, items, latitude, longitude, buyer=None, coupon_code=None):
    from orders.checkout_pricing import calculate_product_subtotal

    config = active_config()
    # Admin commercial rules for this restaurant (restaurant > town > region > global).
    from .commercial import apply_rules
    rules, applied_rules = apply_rules(rules_from_config(config), vendor)
    # The restaurant's billing model (Model A margin or Model B commission).
    from dataclasses import replace as _replace
    from .choice import effective_model
    rules = _replace(rules, pricing_model=effective_model(vendor))

    # Reuse the existing product, variant, stock and customisation checks.
    _, validated = calculate_product_subtotal(vendor, items)

    lines, order_items = [], []
    for item in validated:
        mode = getattr(item['product'], 'gst_pricing_mode', 'exclusive')
        unit = before_gst_price(item['price'], mode, rules.restaurant_gst_rate)
        lines.append(LineItem(unit, item['quantity']))
        order_items.append(dict(
            item,
            price=buyer_unit_price(unit, rules),     # what the buyer pays (Model A adds the margin)
            seller_price=unit,
            gst_rate=rules.restaurant_gst_rate,
            pricing_mode='exclusive',
            line_total=money(buyer_unit_price(unit, rules) * item['quantity']),
        ))

    distance = trusted_distance_km(vendor, latitude, longitude)
    breakdown = calculate(lines, distance, rules)
    # Restaurant coupon on an online order (founder's addendum A, 12 Dec 2026).
    coupon_info = None
    if coupon_code:
        from offers import rewards, univerin
        from offers.online import resolve
        from offers.service import CouponError
        from offers.views import headline
        from .engine import Discounts
        # One offer per order: UNIVERIN's own (UNIVERIN pays) or the restaurant's.
        ours = univerin.find(coupon_code)
        reward = None if ours else rewards.find(coupon_code, buyer)
        try:
            if reward:
                c, rest, uni = reward, Decimal('0.00'), rewards.check(reward, vendor, buyer, breakdown.food_value)
                headline = rewards.headline
            elif ours:
                c, rest, uni = ours, Decimal('0.00'), univerin.check(ours, vendor, buyer, breakdown.food_value, order_items)
                headline = univerin.headline
            else:
                c, rest, uni = resolve(vendor, buyer, coupon_code, breakdown.food_value)
        except CouponError as exc:
            raise ValueError(str(exc))
        breakdown = calculate(lines, distance, rules, Discounts(restaurant_funded=rest, univerin_funded=uni))
        coupon_info = {'id': str(c.id), 'paid_by': 'univerin' if ours or reward else 'restaurant', 'code': c.code,
                       'name': rewards.name(c) if reward else c.name, 'headline': headline(c), 'reward': bool(reward),
                       'restaurant_funded': str(rest), 'univerin_funded': str(uni),
                       'discount': str(rest + uni), 'food_value': str(breakdown.food_value)}
    total = breakdown.customer_total
    if total <= 0:
        raise ValueError('Checkout amount must be positive.')

    return {
        'subtotal': breakdown.food_taxable_value + breakdown.restaurant_gst,
        'items': order_items,
        'delivery_fee_incl_gst': breakdown.customer_delivery_fee + breakdown.delivery_gst,
        'platform_fee': breakdown.platform_fee,
        'platform_fee_with_gst': breakdown.platform_fee + breakdown.platform_gst,
        'total_before_rounding': total,
        'total': total,
        'amount_paise': int(total * 100),
        # The exact rule versions used are saved with the order (detail JSON).
        'billing': {**breakdown.as_dict(), 'applied_rules': applied_rules,
                    # Shown next to each GST line in the app (founder, 11 Dec 2026).
                    'gst_rates': {'food': str(rules.restaurant_gst_rate.normalize()),
                                  'delivery': str(rules.delivery_gst_rate.normalize()),
                                  'platform': str(rules.platform_gst_rate.normalize())},
                    'coupon': coupon_info},
        'billing_config_id': str(config.pk) if config else None,
    }


def order_fields(billing: dict) -> dict:
    """Values for the existing Order money columns, taken from the breakdown."""
    return {
        'delivery_fee': Decimal(billing['customer_delivery_fee']),
        'gst_on_delivery': Decimal(billing['delivery_gst']),
        'commission_amount': Decimal(billing['commission']),
        'gst_on_platform': Decimal(billing['platform_gst']),
    }


def commission_rate(billing_config_id, billing=None):
    """The commission % used for this order: a commercial rule's, else the config's."""
    from .models import PricingConfig
    from .engine import PricingRules
    for applied in (billing or {}).get('applied_rules') or []:
        if applied.get('type') == 'commission_rate':
            return Decimal(applied['value'])
    if billing_config_id:
        config = PricingConfig.objects.filter(pk=billing_config_id).first()
        if config:
            return config.commission_rate
    return PricingRules().commission_rate


def save_for_order(order, billing: dict, billing_config_id=None):
    """Save the breakdown with the order (once)."""
    from .models import OrderPricingBreakdown, PricingConfig
    config = PricingConfig.objects.filter(pk=billing_config_id).first() if billing_config_id else None
    from django.db import models as dj
    fields = {}
    for f in OrderPricingBreakdown._meta.fields:
        if f.name in billing and f.name not in ('id', 'order', 'config', 'created_at', 'detail'):
            value = billing[f.name]
            fields[f.name] = Decimal(value) if isinstance(f, dj.DecimalField) else value
    saved, created = OrderPricingBreakdown.objects.get_or_create(
        order=order, defaults=dict(fields, config=config, detail=billing))
    if created and billing.get('coupon'):
        from offers.online import record_for_order
        record_for_order(order, billing['coupon'])
    return saved


BILL_LINES = ('food_value', 'restaurant_discount', 'univerin_discount', 'restaurant_gst', 'customer_delivery_fee',
              'delivery_gst', 'platform_fee', 'platform_gst', 'customer_total')


def customer_bill(order):
    """The bill the customer paid, line by line, as saved with the order. None for old-billing orders."""
    saved = getattr(order, 'pricing_breakdown', None)
    if saved is None:
        return None
    return {**{k: str(getattr(saved, k)) for k in BILL_LINES}, 'free_delivery': saved.free_delivery,
            'gst_rates': (saved.detail or {}).get('gst_rates'), 'band_delivery_fee': (saved.detail or {}).get('band_delivery_fee')}
