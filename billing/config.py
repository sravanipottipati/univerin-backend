"""Pick the pricing rules to use, and save a breakdown with an order."""
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from .engine import PricingRules


def billing_v2_enabled(user=None):
    """New billing stays off until the founder and the CA approve it.

    BILLING_V2_TEST_PHONES (comma-separated phone numbers in Railway) turns it
    on for those buyers only, so the founder can try it on his own account
    while every other buyer keeps the current billing.
    """
    if getattr(settings, 'BILLING_V2_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', None) if user is not None else None
    return bool(phone) and phone in getattr(settings, 'BILLING_V2_TEST_PHONES', ())


def active_config(at=None):
    """The newest approved PricingConfig in effect at `at`, or None."""
    from .models import PricingConfig
    at = at or timezone.now()
    return (PricingConfig.objects
            .filter(is_approved=True, effective_from__lte=at)
            .prefetch_related('bands')
            .order_by('-effective_from')
            .first())


def far_bands():
    """The 6-10 km bands, when DELIVERY_UP_TO_10KM is on; else none."""
    from django.conf import settings
    if not getattr(settings, 'DELIVERY_UP_TO_10KM', False):
        return ()
    return ((Decimal('8'), Decimal(str(settings.DELIVERY_FEE_8KM))),
            (Decimal('10'), Decimal(str(settings.DELIVERY_FEE_10KM))))


def with_far_bands(rules):
    """Add the 8 and 10 km bands after the last band (only bands beyond it)."""
    from dataclasses import replace
    extra = far_bands()
    if not extra:
        return rules
    last = max(limit for limit, _ in rules.delivery_bands)
    more = tuple(b for b in extra if b[0] > last)
    return replace(rules, delivery_bands=tuple(rules.delivery_bands) + more) if more else rules


def with_smart_delivery(rules):
    """Founder's delivery rules (31 Dec 2026), when SMART_DELIVERY_FEES is on."""
    from dataclasses import replace
    from django.conf import settings
    if not getattr(settings, 'SMART_DELIVERY_FEES', False):
        return rules
    d = lambda name: Decimal(str(getattr(settings, name)))
    return replace(rules, smart_delivery=True, mov=d('SMART_FREE_FROM'), per_km_fee=d('SMART_PER_KM_FEE'),
                   free_from_8km=d('SMART_FREE_FROM_8KM'), free_from_10km=d('SMART_FREE_FROM_10KM'),
                   partner_minimum=d('SMART_PARTNER_MINIMUM'))


def current_settings():
    """The newest Pricing settings version (None: the document's defaults)."""
    from .models import PricingSettings
    return PricingSettings.objects.order_by('-version').first()


def settings_values(row=None):
    from .models import PricingSettings, _default_mov_bands
    row = row or current_settings() or PricingSettings(version=0, mov_bands=_default_mov_bands())
    return row


def with_doc_pricing(rules):
    """Founder's finance document (1 Jan 2027), when DOC_PRICING is on. Replaces the 31 Dec rules."""
    from dataclasses import replace
    from django.conf import settings
    if not getattr(settings, 'DOC_PRICING', False):
        return rules
    row = settings_values()
    bands = tuple(sorted((Decimal(str(km)), Decimal(str(mov))) for km, mov in row.mov_bands))
    rate = Decimal(row.rider_rate)
    return replace(rules, doc_pricing=True, smart_delivery=False, rider_food_share_only=False,
                   univerin_pays_free_delivery=False,
                   margin_rate=Decimal(row.markup_rate), allocation_rate=rate, contribution_rate=rate,
                   partner_minimum=Decimal(row.rider_minimum), per_km_fee=Decimal(row.rider_per_km),
                   mov_bands=bands, mov=bands[0][1], round_rupee=row.round_rupee,
                   delivery_bands=tuple((km, ZERO_FEE) for km, _ in bands),
                   settings_version=str(row.version))


ZERO_FEE = Decimal('0.00')


def rules_from_config(config):
    return with_doc_pricing(with_smart_delivery(with_far_bands(_rules_from_config(config))))


def _rules_from_config(config):
    from django.conf import settings
    pays = getattr(settings, 'FREE_DELIVERY_RIDER_PAY_ENABLED', False)
    only = getattr(settings, 'RIDER_PAY_FOOD_SHARE_ONLY', False)
    if config is None:
        return PricingRules(univerin_pays_free_delivery=pays, rider_food_share_only=only)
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
        margin_rate=config.margin_rate,
        allocation_rate=config.allocation_rate,
        modela_food_gst_on=config.modela_food_gst_on,
        modela_margin_gst_rate=config.modela_margin_gst_rate,
        modela_delivery_value_method=config.modela_delivery_value_method,
        univerin_pays_free_delivery=pays,
        rider_food_share_only=only,
    )
    if bands:
        kwargs['delivery_bands'] = bands
    return PricingRules(**kwargs)
