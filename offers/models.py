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
    """An offer UNIVERIN pays for (founder, 15 Dec 2026).

    Made by the Super Admin on the admin website. The whole discount is
    UNIVERIN's cost: the menu price, the restaurant's settlement and the rider's
    pay stay exactly as they would be without it. It stops when its budget is used.
    """
    TYPES = (('percent', 'Percentage off'), ('flat', 'Fixed amount off'))
    TARGETS = (('all', 'All restaurants'), ('towns', 'Towns'), ('restaurants', 'Chosen restaurants'),
               ('categories', 'Food categories'), ('products', 'Chosen products'))
    STATUSES = (('active', 'Active'), ('paused', 'Paused'), ('ended', 'Ended'),
                ('pending', 'Waiting for approval'), ('rejected', 'Rejected'))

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
    model_a_only = models.BooleanField(default=False)      # only restaurants on Model A
    first_order_only = models.BooleanField(default=False)  # only a buyer's first UNIVERIN order (founder, 29 Dec 2026)
    # Town admins ask for an offer; it works only after the Super Admin approves it (founder, 19 Dec 2026).
    proposed = models.BooleanField(default=False)
    decided_by = models.CharField(max_length=120, blank=True, default='')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True, default='')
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


# ── Buyer rewards, part 1 (founder's Buyer Rewards specification, 19 Dec 2026) ──
def founder_order_steps():
    return [{'min': 350, 'amount': '5'}, {'min': 500, 'amount': '10'}, {'min': 750, 'amount': '15'}]


class RewardPlan(models.Model):
    """One version of the reward amounts. Never edited: a change is a new row, and rewards keep the version they came from."""
    first_amount = _money(default=Decimal('15'))          # 0 = no first-order reward
    milestones = models.JSONField()                       # [{"at": 3, "amount": "20"}, ...], each one is extra
    cycle_days = models.PositiveSmallIntegerField(default=60)
    min_order = _money(default=Decimal('199'))            # food value before GST, to use a reward
    valid_days = models.PositiveSmallIntegerField(default=30)
    # Part 2: bigger orders (by each shop's food value) and Silver / Gold.
    order_steps = models.JSONField(default=founder_order_steps, blank=True)   # [] = off
    order_cap = _money(default=Decimal('15'))             # the most for one payment, even with many shops
    silver_at = models.PositiveSmallIntegerField(default=5)
    silver_amount = _money(default=Decimal('10'))         # 0 = off
    gold_at = models.PositiveSmallIntegerField(default=12)
    gold_amount = _money(default=Decimal('20'))
    level_days = models.PositiveSmallIntegerField(default=90)
    # Part 3: invite a friend. Both buyers get this much. 0 = off
    invite_amount = _money(default=Decimal('25'))
    invite_min = _money(default=Decimal('199'))           # food value of the friend's order
    invite_month_max = models.PositiveSmallIntegerField(default=10)      # the most friends one buyer is rewarded for in a month
    birthday_amount = _money(default=Decimal('50'))       # 0 = off
    birthday_min = _money(default=Decimal('499'))         # food value to use it, so UNIVERIN does not lose on the order
    birthday_days = models.PositiveSmallIntegerField(default=7)
    reason = models.CharField(max_length=300, blank=True, default='')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class RewardTown(models.Model):
    """A town where buyers get rewards, and the most UNIVERIN gives there in a month."""
    town = models.CharField(max_length=100, unique=True)
    is_on = models.BooleanField(default=False)
    on_since = models.DateTimeField(null=True, blank=True)        # only orders delivered after this count
    monthly_budget = _money(default=Decimal('0'))
    updated_by = models.CharField(max_length=120, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)


class RewardCycle(models.Model):
    """A buyer's 60 days in a town. The milestones are fixed when it starts, so a later change never breaks a promise."""
    buyer = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='reward_cycles')
    town = models.CharField(max_length=100)
    milestones = models.JSONField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()

    class Meta:
        ordering = ['-starts_at']
        indexes = [models.Index(fields=['buyer', 'town', 'ends_at'])]


class RewardOccasion(models.Model):
    """One payment that counts. A multi-shop payment has many orders but is counted once."""
    key = models.CharField(max_length=60, unique=True)            # order:<id> or multi:<id>
    cycle = models.ForeignKey(RewardCycle, on_delete=models.CASCADE, related_name='occasions')
    order = models.ForeignKey('orders.Order', on_delete=models.CASCADE, related_name='+')
    counted_at = models.DateTimeField()
    removed_at = models.DateTimeField(null=True, blank=True)      # fully refunded later


class Birthday(models.Model):
    """Only the day and month. The year is never asked."""
    buyer = models.OneToOneField('users.User', on_delete=models.CASCADE, related_name='birthday')
    day = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['month', 'day'])]


class InviteCode(models.Model):
    buyer = models.OneToOneField('users.User', on_delete=models.CASCADE, related_name='invite_code')
    code = models.CharField(max_length=12, unique=True)


class Invite(models.Model):
    """A new buyer who typed a friend's code. A buyer can have only one, for ever."""
    STATUSES = (('waiting', 'No order yet'), ('check', 'To check'), ('due', 'Waiting for budget'), ('done', 'Rewards given'),
                ('rejected', 'Rejected'), ('cancelled', 'Order refunded'))
    inviter = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='invites_sent')
    friend = models.OneToOneField('users.User', on_delete=models.CASCADE, related_name='invited_by')
    status = models.CharField(max_length=10, choices=STATUSES, default='waiting')
    order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    occasion = models.ForeignKey(RewardOccasion, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    amount = _money(default=Decimal('0'))                 # fixed when the friend's order is delivered
    why = models.CharField(max_length=300, blank=True, default='')
    decided_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['inviter', 'status'])]


class BuyerReward(models.Model):
    """A discount for one later order. It is never money: it cannot be sent, added to or taken out."""
    KINDS = (('first', 'First order'), ('repeat', 'Repeat orders'), ('order', 'Bigger order'), ('silver', 'Silver'), ('gold', 'Gold'),
             ('invite', 'Invited a friend'), ('invited', 'Joined with a friend'), ('birthday', 'Birthday'))
    STATUSES = (('active', 'Not used yet'), ('used', 'Used'), ('expired', 'Expired'), ('reversed', 'Taken back'))
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=20, unique=True)
    buyer = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='rewards')
    town = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=KINDS)
    milestone = models.PositiveSmallIntegerField(default=0)       # 3, 5 or 10 for repeat orders
    amount = _money()
    min_order = _money()
    plan = models.ForeignKey(RewardPlan, on_delete=models.PROTECT, null=True, blank=True)      # empty = the founder's first amounts
    cycle = models.ForeignKey(RewardCycle, on_delete=models.CASCADE, null=True, blank=True, related_name='rewards')     # empty for the inviter
    invite = models.ForeignKey(Invite, on_delete=models.CASCADE, null=True, blank=True, related_name='rewards')
    occasion = models.ForeignKey(RewardOccasion, on_delete=models.CASCADE, null=True, blank=True, related_name='rewards')   # empty: invite from a non-Model A order
    source_order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')  # bigger order: the order it is for
    month = models.CharField(max_length=7, blank=True, default='')                # Silver and Gold: 2026-12, one coupon a month. Birthday: B2026
    status = models.CharField(max_length=10, choices=STATUSES, default='active')
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    used_order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-issued_at']
        indexes = [models.Index(fields=['buyer', 'status']), models.Index(fields=['town', 'issued_at'])]
        constraints = [
            models.UniqueConstraint(fields=['buyer'], condition=models.Q(kind='first') & ~models.Q(status='reversed'),
                                    name='one_first_reward_per_buyer'),
            models.UniqueConstraint(fields=['cycle', 'milestone'], condition=models.Q(kind='repeat') & ~models.Q(status='reversed'),
                                    name='one_reward_per_milestone'),
            models.UniqueConstraint(fields=['source_order'], condition=models.Q(kind='order'), name='one_reward_per_big_order'),
            models.UniqueConstraint(fields=['buyer', 'month'], condition=models.Q(kind__in=('silver', 'gold')) & ~models.Q(status='reversed'),
                                    name='one_level_reward_per_month'),
            models.UniqueConstraint(fields=['buyer', 'month'], condition=models.Q(kind='birthday'), name='one_birthday_reward_per_year'),
            models.UniqueConstraint(fields=['invite', 'kind'], condition=models.Q(invite__isnull=False), name='one_reward_each_per_invite'),
        ]


class RewardEvent(models.Model):
    """The reward ledger: one row for everything that happens to a reward. Rows are only ever added."""
    KINDS = (('issued', 'Given'), ('used', 'Used'), ('returned', 'Order cancelled, reward given back'), ('expired', 'Expired'),
             ('reversed', 'Taken back'), ('used_again', 'Used on a second order paid at the same time'))
    reward = models.ForeignKey(BuyerReward, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=12, choices=KINDS)
    amount = _money()
    order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    note = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError('The reward ledger cannot be changed.')
        super().save(*args, **kwargs)
