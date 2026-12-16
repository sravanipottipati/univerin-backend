"""Restaurant coupons with dine-in QR redemption (founder's addendum A, 12 Dec 2026).

A restaurant creates a coupon → the Super Admin approves it (setting) → buyers
claim it and get a unique, unguessable token shown as a QR code plus a short
code → restaurant staff scan or type it → the server checks everything and
records the redemption once. Reversals need a reason and are audited.

Dine-in bills are paid to the restaurant directly; dine-in discounts are kept
out of delivery settlements. Funding (restaurant / UNIVERIN / shared) is saved
on every redemption so spend can be reported separately.
"""
import uuid
from decimal import Decimal

from django.db import models


def _money(**kw):
    return models.DecimalField(max_digits=10, decimal_places=2, **kw)


# A lifetime offer is stored with this far-off end, so every date check keeps working.
LIFETIME_YEAR = 2099


class RestaurantCoupon(models.Model):
    TYPES = (('percent', 'Percentage off'), ('flat', 'Fixed amount off'))
    CHANNELS = (('dine_in', 'Dine-in'), ('online', 'Online orders'), ('both', 'Dine-in and online'))
    FUNDING = (('restaurant', 'Restaurant'), ('univerin', 'UNIVERIN'), ('shared', 'Shared'))
    STATUSES = (('pending', 'Waiting for approval'), ('active', 'Active'), ('paused', 'Paused'),
                ('rejected', 'Rejected'), ('suspended', 'Suspended by UNIVERIN'), ('ended', 'Ended'))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.CASCADE, related_name='coupons')
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=20, unique=True)
    description = models.CharField(max_length=300, blank=True, default='')
    terms = models.TextField(blank=True, default='')
    discount_type = models.CharField(max_length=8, choices=TYPES)
    discount_value = _money()
    min_bill = _money(default=Decimal('0'))
    max_discount = _money(null=True, blank=True)
    channel = models.CharField(max_length=8, choices=CHANNELS, default='dine_in')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    days = models.JSONField(default=list, blank=True)          # 0=Mon … 6=Sun; empty = every day
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    total_quantity = models.PositiveIntegerField(null=True, blank=True)   # empty = no limit
    per_customer_limit = models.PositiveIntegerField(default=1)
    first_time_only = models.BooleanField(default=False)
    funding = models.CharField(max_length=10, choices=FUNDING, default='restaurant')
    univerin_share_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'))
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    review_note = models.CharField(max_length=300, blank=True, default='')
    reviewed_by = models.CharField(max_length=120, blank=True, default='')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def lifetime(self):
        return self.ends_at.year >= LIFETIME_YEAR

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['vendor', 'status']), models.Index(fields=['status', 'ends_at'])]

    def __str__(self):
        return f'{self.code} ({self.vendor_id})'


class CouponClaim(models.Model):
    """A buyer saved a coupon. The token is what the QR code carries."""
    STATUSES = (('active', 'Ready to use'), ('redeemed', 'Used'), ('cancelled', 'Cancelled'))

    coupon = models.ForeignKey(RestaurantCoupon, on_delete=models.CASCADE, related_name='claims')
    buyer = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='coupon_claims')
    token = models.CharField(max_length=64, unique=True)
    short_code = models.CharField(max_length=10, unique=True)
    status = models.CharField(max_length=10, choices=STATUSES, default='active')
    claimed_at = models.DateTimeField(auto_now_add=True)
    reminded_at = models.DateTimeField(null=True, blank=True)   # "ends tomorrow" reminder sent

    class Meta:
        ordering = ['-claimed_at']
        indexes = [models.Index(fields=['buyer', 'status'])]


class CouponRedemption(models.Model):
    """One use of a claim at the restaurant. Reversal keeps the record."""
    claim = models.ForeignKey(CouponClaim, on_delete=models.PROTECT, related_name='redemptions')
    coupon = models.ForeignKey(RestaurantCoupon, on_delete=models.PROTECT, related_name='redemptions')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.PROTECT, related_name='coupon_redemptions')
    buyer = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='coupon_redemptions')
    channel = models.CharField(max_length=8, default='dine_in')
    order = models.ForeignKey('orders.Order', null=True, blank=True, on_delete=models.PROTECT, related_name='coupon_redemptions')
    bill_amount = _money()
    discount_amount = _money()
    restaurant_funded = _money()
    univerin_funded = _money()
    redeemed_by = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='+')
    redeemed_at = models.DateTimeField(auto_now_add=True)
    request_id = models.CharField(max_length=64, unique=True)   # makes a repeated tap safe
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.CharField(max_length=120, blank=True, default='')
    reverse_reason = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        ordering = ['-redeemed_at']
        indexes = [models.Index(fields=['vendor', 'redeemed_at']), models.Index(fields=['coupon', 'reversed_at'])]


class UniverinOffer(models.Model):
    """An offer UNIVERIN pays for (founder, point 13, 15 Dec 2026).

    Made by the Super Admin on the admin website. The whole discount is
    UNIVERIN's cost: the menu price, the restaurant's settlement and the rider's
    pay stay exactly as they would be without it. It stops when its budget is used.
    """
    TYPES = (('percent', 'Percentage off'), ('flat', 'Fixed amount off'))
    TARGETS = (('all', 'All restaurants'), ('towns', 'Towns'), ('restaurants', 'Chosen restaurants'),
               ('categories', 'Food categories'), ('products', 'Chosen products'))
    STATUSES = (('active', 'Active'), ('paused', 'Paused'), ('ended', 'Ended'))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=20, unique=True)
    discount_type = models.CharField(max_length=8, choices=TYPES)
    discount_value = _money()
    max_discount = _money(null=True, blank=True)          # always set for a percentage
    min_order = _money(default=Decimal('0'))              # food value before GST
    target = models.CharField(max_length=12, choices=TARGETS, default='all')
    towns = models.JSONField(default=list, blank=True)
    categories = models.JSONField(default=list, blank=True)
    vendors = models.ManyToManyField('vendors.Vendor', blank=True, related_name='univerin_offers')
    products = models.ManyToManyField('vendors.Product', blank=True, related_name='univerin_offers')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    per_buyer_limit = models.PositiveIntegerField(default=1)
    budget = _money()
    status = models.CharField(max_length=10, choices=STATUSES, default='active')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def lifetime(self):
        return self.ends_at.year >= LIFETIME_YEAR

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'ends_at'])]

    def __str__(self):
        return f'{self.code} (UNIVERIN)'


class UniverinOfferUse(models.Model):
    """One order that used a UNIVERIN offer. A cancelled order gives the money back."""
    offer = models.ForeignKey(UniverinOffer, on_delete=models.PROTECT, related_name='uses')
    order = models.OneToOneField('orders.Order', on_delete=models.PROTECT, related_name='univerin_offer_use')
    buyer = models.ForeignKey('users.User', on_delete=models.PROTECT, related_name='univerin_offer_uses')
    food_value = _money()
    discount = _money()
    used_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        ordering = ['-used_at']
        indexes = [models.Index(fields=['offer', 'released_at']), models.Index(fields=['buyer', 'offer'])]
