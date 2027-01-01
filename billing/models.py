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
    # Model A (founder's brief, 13 Dec 2026). Tax settings wait for the CA.
    margin_rate = _rate('25')
    allocation_rate = _rate('10')
    modela_food_gst_on = models.CharField(max_length=10, default='buyer',
                                          choices=(('buyer', 'Price the buyer pays'), ('seller', 'Seller price')))
    modela_margin_gst_rate = _rate('0')
    modela_delivery_value_method = models.CharField(max_length=30, choices=DELIVERY_VALUE_CHOICES, default='fee_only')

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
    # Model A / Model B (13 Dec 2026). Model B orders keep zero in the Model A columns.
    pricing_model = models.CharField(max_length=1, default='B')
    seller_food_value = _money(default=Decimal('0'))
    univerin_margin = _money(default=Decimal('0'))
    delivery_allocation = _money(default=Decimal('0'))
    remaining_margin = _money(default=Decimal('0'))
    margin_gst = _money(default=Decimal('0'))
    detail = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Pricing for order {self.order_id}'


class IncentiveRule(models.Model):
    """Extra pay per delivery for partners (founder, 11 Dec 2026: peak and rain
    incentives, set by admin per town or for all towns).

    A rule applies to a delivery completed while it is switched on, inside its
    date range (if any), on its days (if any) and inside its daily hours (if any).
    For each kind, a town's own rule wins over an all-towns rule, and the
    highest amount wins; different kinds add up (peak + rain).
    """
    KIND_PEAK, KIND_RAIN, KIND_OTHER, KIND_FESTIVAL = 'peak', 'rain', 'other', 'festival'
    KINDS = ((KIND_PEAK, 'Peak hours'), (KIND_RAIN, 'Rain'), (KIND_OTHER, 'Other bonus'), (KIND_FESTIVAL, 'Festival'))

    kind = models.CharField(max_length=10, choices=KINDS)
    name = models.CharField(max_length=80)
    town = models.CharField(max_length=100, blank=True, default='', help_text='Empty = all towns')
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    days = models.JSONField(default=list, blank=True, help_text='0=Mon … 6=Sun; empty = every day')
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # Festival campaigns (Rewards Guide, 28 Dec 2026): extra per delivery, plus a day milestone
    # [{"min": 8, "amount": "100"}, {"min": 12, "amount": "200"}]; only the highest is paid.
    milestones = models.JSONField(default=list, blank=True)
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} (₹{self.amount}, {self.town or "all towns"})'


class PartnerEarning(models.Model):
    """What a delivery partner earned for one delivered order, saved once."""
    order = models.OneToOneField('orders.Order', on_delete=models.PROTECT, related_name='partner_earning')
    partner = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='delivery_earnings')
    town = models.CharField(max_length=100, blank=True, default='')
    base_pay = _money()
    incentive = _money(default=Decimal('0'))
    incentive_detail = models.JSONField(default=list, blank=True)
    total = _money()
    delivered_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-delivered_at']
        indexes = [models.Index(fields=['partner', 'delivered_at']), models.Index(fields=['town', 'delivered_at'])]

    def __str__(self):
        return f'₹{self.total} for order {self.order_id}'


class Settlement(models.Model):
    """One payout run for restaurants or delivery partners over a period (Phase 7).

    Draft → approved → (lines marked paid one by one). A draft can be cancelled,
    which frees its orders for another run. Orders and partner earnings are
    linked to a line, so nothing is ever paid twice.
    """
    KIND_RESTAURANT, KIND_PARTNER = 'restaurant', 'partner'
    KINDS = ((KIND_RESTAURANT, 'Restaurants'), (KIND_PARTNER, 'Delivery partners'))
    STATUSES = (('draft', 'Draft'), ('approved', 'Approved'), ('cancelled', 'Cancelled'))

    kind = models.CharField(max_length=12, choices=KINDS)
    period_from = models.DateField()
    period_to = models.DateField()
    towns = models.JSONField(default=list, blank=True, help_text='Empty = all towns the creator could see')
    status = models.CharField(max_length=10, choices=STATUSES, default='draft')
    note = models.TextField(blank=True, default='')
    created_by = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.CharField(max_length=120, blank=True, default='')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class SettlementLine(models.Model):
    """What one restaurant or partner is paid (or owes) in a settlement."""
    STATUSES = (('pending', 'Pending'), ('paid', 'Paid'), ('on_hold', 'On hold'))

    settlement = models.ForeignKey(Settlement, on_delete=models.CASCADE, related_name='lines')
    vendor = models.ForeignKey('vendors.Vendor', null=True, blank=True, on_delete=models.PROTECT, related_name='settlement_lines')
    partner = models.ForeignKey('users.User', null=True, blank=True, on_delete=models.PROTECT, related_name='settlement_lines')
    payee_name = models.CharField(max_length=200)
    town = models.CharField(max_length=100, blank=True, default='')
    orders = models.PositiveIntegerField(default=0)
    gross = _money(default=Decimal('0'))          # restaurant: food value; partner: pay + incentives
    deductions = _money(default=Decimal('0'))     # restaurant: commission, GST, contribution, TDS; partner: COD cash held
    amount = _money(default=Decimal('0'))         # gross - deductions (negative: payee owes UNIVERIN)
    detail = models.JSONField(default=dict, blank=True)
    bank = models.JSONField(default=dict, blank=True)  # snapshot of bank details at creation
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.CharField(max_length=120, blank=True, default='')
    payment_ref = models.CharField(max_length=100, blank=True, default='')
    hold_reason = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        ordering = ['-amount']


class SettlementOrder(models.Model):
    """An order counted in a settlement line; one per order and payee kind."""
    line = models.ForeignKey(SettlementLine, on_delete=models.CASCADE, related_name='order_links')
    order = models.ForeignKey('orders.Order', on_delete=models.PROTECT, related_name='settlement_links')
    kind = models.CharField(max_length=12)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['order', 'kind'], name='order_settled_once_per_kind')]


class PricingModelRequest(models.Model):
    """A restaurant asks to change its billing model (founder's brief, 13 Dec 2026).

    The Town Admin (or above) approves; the new model starts the next day at
    midnight. Kept forever as the agreement history: who asked, who decided,
    old and new model, reason, dates.
    """
    STATUSES = (('pending', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'),
                ('withdrawn', 'Withdrawn'))
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.CASCADE, related_name='model_requests')
    from_model = models.CharField(max_length=1)
    to_model = models.CharField(max_length=1)
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    requested_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.CharField(max_length=120, blank=True, default='')
    decided_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True, default='')
    starts_at = models.DateTimeField(null=True, blank=True)
    terms = models.JSONField(default=dict, blank=True)        # the rates shown to the seller when they chose

    class Meta:
        ordering = ['-requested_at']


class BonusPlan(models.Model):
    """One version of the daily bonus amounts (founder, 18 Dec 2026). Never edited: a change
    makes a new version that starts on a later day, so no day changes while partners work."""
    tiers = models.JSONField()                     # [{"min": 5, "amount": "30"}, ...]
    effective_from = models.DateField()
    reason = models.CharField(max_length=300, blank=True, default='')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-effective_from', '-id']


class TownBonus(models.Model):
    """The daily bonus in one town: the days it runs and the most it may cost in a month."""
    town = models.CharField(max_length=100, unique=True)
    runs_from = models.DateField(null=True, blank=True)      # empty: never switched on
    runs_until = models.DateField(null=True, blank=True)     # the last day, once switched off
    monthly_budget = _money(default=Decimal('10000'))
    updated_by = models.CharField(max_length=120, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['town']

    def runs_on(self, day):
        return bool(self.runs_from and self.runs_from <= day and (self.runs_until is None or day <= self.runs_until))


class PartnerReward(models.Model):
    """One reward of a delivery partner, apart from the pay of each order. `event_id` stops
    the same reward being given twice. Paid through the partner settlements."""
    KINDS = (('session', 'Daily bonus'), ('referral', 'Rider referral'), ('monthly', 'Monthly status'),
             ('champion', 'Gold Champion of the Month'), ('festival', 'Festival milestone'))
    STATUSES = (('approved', 'Approved'), ('held', 'Waiting for a check'), ('rejected', 'Rejected'))
    REASONS = (('', ''), ('budget', 'The town budget for this month is used'),
               ('same_customer', 'Many orders from one customer'), ('decided', 'Decided by an admin'),
               ('quality', 'Low customer ratings this month'))
    event_id = models.CharField(max_length=200, unique=True)
    partner = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='partner_rewards')
    kind = models.CharField(max_length=12, choices=KINDS, default='session')
    town = models.CharField(max_length=100)
    day = models.DateField()
    deliveries = models.PositiveIntegerField(default=0)
    amount = _money()
    status = models.CharField(max_length=10, choices=STATUSES)
    reason_code = models.CharField(max_length=20, choices=REASONS, blank=True, default='')
    reason = models.CharField(max_length=300, blank=True, default='')
    detail = models.JSONField(default=dict, blank=True)      # the plan and tier used
    decided_by = models.CharField(max_length=120, blank=True, default='')
    settlement_line = models.ForeignKey(SettlementLine, null=True, blank=True, on_delete=models.PROTECT, related_name='rewards')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-day', '-id']
        indexes = [models.Index(fields=['town', 'day']), models.Index(fields=['partner', 'day'])]


def _default_mov_bands():
    return [['2', '199'], ['4', '199'], ['6', '199'], ['8', '499'], ['10', '799']]


class PricingSettings(models.Model):
    """Founder's finance document (1 Jan 2027): the pricing numbers the Super Admin changes without code.

    Never edited: every save is a new version (who, when, why). Orders keep the version they were
    priced with, so past orders never change. Used when DOC_PRICING=True in Railway.
    """
    version = models.PositiveIntegerField(unique=True)
    markup_rate = _rate('20')                 # Model A: added to the restaurant's menu price
    rider_rate = _rate('10')                  # rider's share of the food value (both models)
    rider_minimum = _money(default=Decimal('25.00'))
    rider_per_km = _money(default=Decimal('10.00'))
    mov_bands = models.JSONField(default=_default_mov_bands)     # [[up to km, free-delivery MOV], ...]
    round_rupee = models.BooleanField(default=True)
    gateway_rate = _rate('2')                 # Razorpay % (reports and the simulator)
    gateway_gst_rate = _rate('18')
    reason = models.TextField(blank=True, default='')
    created_by = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-version']

    def __str__(self):
        return f'Pricing settings v{self.version}'
