"""Billing phase 1: pricing rules and the saved price breakdown of each order."""
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models


def _money(**kw):
    return models.DecimalField(max_digits=12, decimal_places=2, **kw)


def _rate(default):
    return models.DecimalField(max_digits=6, decimal_places=3, default=Decimal(default))


class PricingConfig(models.Model):
    """One version of the pricing and tax rules.

    Rules are never edited after approval: a change is a new version with its own
    effective date, so past orders keep the rules they were priced with.
    """
    DELIVERY_VALUE_CHOICES = (
        ('fee_plus_contribution', 'Customer delivery fee + restaurant contribution'),
        ('fee_only', 'Customer delivery fee only'),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.CharField(max_length=40, unique=True)
    effective_from = models.DateTimeField()
    is_approved = models.BooleanField(default=False)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.PROTECT, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    legal_reference = models.TextField(blank=True, default='')
    notes = models.TextField(blank=True, default='')

    platform_fee = _money(default=Decimal('10.00'))
    platform_gst_rate = _rate('18')
    commission_rate = _rate('10')
    commission_gst_rate = _rate('18')
    contribution_rate = _rate('10')
    mov = _money(default=Decimal('350.00'))
    restaurant_gst_rate = _rate('5')
    delivery_gst_rate = _rate('5')
    delivery_value_method = models.CharField(max_length=30, choices=DELIVERY_VALUE_CHOICES,
                                             default='fee_plus_contribution')
    tds_rate = _rate('0')

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-effective_from']

    def __str__(self):
        state = 'approved' if self.is_approved else 'draft'
        return f'Pricing {self.version} ({state}, from {self.effective_from:%Y-%m-%d})'


class DeliveryBand(models.Model):
    """Base delivery fee for distances up to `up_to_km` (inclusive)."""
    config = models.ForeignKey(PricingConfig, on_delete=models.CASCADE, related_name='bands')
    up_to_km = models.DecimalField(max_digits=6, decimal_places=2)
    fee = _money()

    class Meta:
        ordering = ['up_to_km']
        unique_together = [('config', 'up_to_km')]

    def __str__(self):
        return f'up to {self.up_to_km} km: Rs {self.fee}'


class OrderPricingBreakdown(models.Model):
    """The full price breakdown saved with an order, never recalculated later."""
    order = models.OneToOneField('orders.Order', on_delete=models.PROTECT,
                                 related_name='pricing_breakdown')
    config = models.ForeignKey(PricingConfig, null=True, blank=True, on_delete=models.PROTECT)
    rules_version = models.CharField(max_length=40)
    engine_version = models.CharField(max_length=10)

    food_value = _money()
    restaurant_discount = _money(default=Decimal('0'))
    univerin_discount = _money(default=Decimal('0'))
    food_taxable_value = _money()
    restaurant_gst = _money()
    commission = _money()
    commission_gst = _money()
    delivery_contribution = _money()
    distance_km = models.DecimalField(max_digits=6, decimal_places=2)
    customer_delivery_fee = _money()
    delivery_taxable_value = _money()
    delivery_gst = _money()
    platform_fee = _money()
    platform_gst = _money()
    customer_total = _money()
    partner_compensation = _money()
    restaurant_tds = _money(default=Decimal('0'))
    restaurant_settlement = _money()
    univerin_revenue = _money()
    gst_liability = _money()
    free_delivery = models.BooleanField(default=False)
    detail = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Pricing for order {self.order_id}'
