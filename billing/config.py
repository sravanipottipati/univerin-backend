"""Pick the pricing rules to use, and save a breakdown with an order."""
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from .engine import PricingRules


def billing_v2_enabled():
    """New billing stays off until the founder and the CA approve it."""
    return bool(getattr(settings, 'BILLING_V2_ENABLED', False))


def active_config(at=None):
    """The newest approved PricingConfig in effect at `at`, or None."""
    from .models import PricingConfig
    at = at or timezone.now()
    return (PricingConfig.objects
            .filter(is_approved=True, effective_from__lte=at)
            .prefetch_related('bands')
            .order_by('-effective_from')
            .first())


def rules_from_config(config):
    if config is None:
        return PricingRules()
    bands = tuple((Decimal(b.up_to_km), Decimal(b.fee)) for b in config.bands.all())
    kwargs = dict(
        platform_fee=config.platform_fee,
        platform_gst_rate=config.platform_gst_rate,
        commission_rate=config.commission_rate,
        commission_gst_rate=config.commission_gst_rate,
        contribution_rate=config.contribution_rate,
        mov=config.mov,
        restaurant_gst_rate=config.restaurant_gst_rate,
        delivery_gst_rate=config.delivery_gst_rate,
        delivery_value_method=config.delivery_value_method,
        tds_rate=config.tds_rate,
        version=config.version,
    )
    if bands:
        kwargs['delivery_bands'] = bands
    return PricingRules(**kwargs)


def save_breakdown(order, breakdown, config=None):
    """Store an order's breakdown once. A second call returns the saved one."""
    from .models import OrderPricingBreakdown
    fields = {
        name: getattr(breakdown, name) for name in (
            'food_value', 'restaurant_discount', 'univerin_discount', 'food_taxable_value',
            'restaurant_gst', 'commission', 'commission_gst', 'delivery_contribution',
            'distance_km', 'customer_delivery_fee', 'delivery_taxable_value', 'delivery_gst',
            'platform_fee', 'platform_gst', 'customer_total', 'partner_compensation',
            'restaurant_tds', 'restaurant_settlement', 'univerin_revenue', 'gst_liability',
            'free_delivery', 'rules_version', 'engine_version')
    }
    saved, _ = OrderPricingBreakdown.objects.get_or_create(
        order=order,
        defaults=dict(fields, config=config, detail=breakdown.as_dict()),
    )
    return saved
