"""Delivery partner security deposit (founder's document v2.0, 24 Dec 2026).

Every money movement is one DepositTransaction line. Lines are never changed or deleted: a mistake is
corrected with a REVERSAL line. The account keeps running totals, always equal to the sum of its lines
(checked in tests and by `DepositAccount.ledger_matches()`). Money is kept as exact rupees with paise (Decimal).

A coupon waiver (Phase 2) is not cash: it is a WAIVER line with no effect on the refundable balance.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models

D0 = Decimal('0.00')


def money_field(**kw):
    return models.DecimalField(max_digits=10, decimal_places=2, default=D0, **kw)


class DepositAccount(models.Model):
    NOT_PAID, PAID, WAIVED, TOP_UP, CLOSED = 'not_paid', 'paid', 'waived', 'top_up', 'closed'
    PLAN, PLAN_DUE = 'plan', 'plan_due'      # founder's code (28 Dec 2026): free month, then paid in parts
    STATUSES = ((NOT_PAID, 'Not paid'), (PAID, 'Paid'), (WAIVED, 'Waived by coupon'),
                (TOP_UP, 'Top-up needed'), (CLOSED, 'Closed and refunded'),
                (PLAN, 'Paying in parts'), (PLAN_DUE, 'A part is due'))

    partner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='deposit')
    town = models.CharField(max_length=100, blank=True, default='')
    required_amount = money_field()          # fixed when the account is made; a later setting change does not charge anyone
    collected = money_field()                # first cash payment(s)
    waived = money_field()                   # coupon waiver, not cash (Phase 2)
    adjusted = money_field()                 # approved losses taken from the deposit (Phase 3)
    replenished = money_field()              # top-ups after a loss (Phase 3)
    refunded = money_field()                 # paid back after closing (Phase 4)
    balance = money_field()                  # refundable cash UNIVERIN holds for this partner
    # Founder's code (28 Dec 2026): no deposit until plan_starts_at, then `plan_parts` equal parts, one every
    # `plan_every_days`. The rider keeps taking orders while the parts that are due are paid.
    coupon = models.ForeignKey('DepositCoupon', null=True, blank=True, on_delete=models.PROTECT, related_name='accounts')
    plan_starts_at = models.DateTimeField(null=True, blank=True)
    plan_parts = models.PositiveSmallIntegerField(default=0)
    plan_every_days = models.PositiveSmallIntegerField(default=7)
    status = models.CharField(max_length=10, choices=STATUSES, default=NOT_PAID, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def ledger_matches(self):
        """True when the totals match the ledger lines."""
        lines = list(self.lines.all())
        cash = sum((l.amount for l in lines if l.kind != DepositTransaction.WAIVER), D0)
        return cash == self.balance and (lines[-1].balance_after if lines else D0) == self.balance

    def __str__(self):
        return f'Deposit of {self.partner_id}: {self.balance} ({self.status})'


class DepositTransaction(models.Model):
    COLLECTION, WAIVER, ADJUSTMENT, REPLENISHMENT, REFUND, REVERSAL = (
        'collection', 'waiver', 'adjustment', 'replenishment', 'refund', 'reversal')
    KINDS = ((COLLECTION, 'Deposit paid'), (WAIVER, 'Waived by coupon'), (ADJUSTMENT, 'Approved loss adjustment'),
             (REPLENISHMENT, 'Top-up paid'), (REFUND, 'Refund paid'), (REVERSAL, 'Correction'))

    account = models.ForeignKey(DepositAccount, on_delete=models.PROTECT, related_name='lines')
    kind = models.CharField(max_length=14, choices=KINDS)
    amount = models.DecimalField(max_digits=10, decimal_places=2)        # + money in, − money out (0 for a waiver's cash effect)
    balance_after = models.DecimalField(max_digits=10, decimal_places=2)
    reference = models.CharField(max_length=40, unique=True)             # DEP-20261224-7K2QD, shown on receipts
    gateway_payment_id = models.CharField(max_length=60, null=True, blank=True, unique=True)  # one payment counts once
    gateway_order_id = models.CharField(max_length=60, blank=True, default='')
    description = models.CharField(max_length=300, blank=True, default='')
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.PROTECT, related_name='reversed_by')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError('Deposit ledger lines cannot be changed. Add a reversal line instead.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Deposit ledger lines cannot be deleted. Add a reversal line instead.')


class DepositPayment(models.Model):
    """One Razorpay order for a deposit or a top-up. The server decides when it is paid."""
    INITIAL, TOP_UP = 'initial', 'top_up'
    CREATED, PAID, FAILED = 'created', 'paid', 'failed'
    account = models.ForeignKey(DepositAccount, on_delete=models.PROTECT, related_name='payments')
    purpose = models.CharField(max_length=10, choices=((INITIAL, 'Deposit'), (TOP_UP, 'Top-up')))
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    razorpay_order_id = models.CharField(max_length=60, unique=True)
    razorpay_payment_id = models.CharField(max_length=60, blank=True, default='')
    status = models.CharField(max_length=8, choices=((CREATED, 'Waiting'), (PAID, 'Paid'), (FAILED, 'Failed')), default=CREATED)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    @property
    def amount_paise(self):
        return int((self.amount * 100).to_integral_value())


class DepositCoupon(models.Model):
    """A code the Super Admin gives riders (founder, 28 Dec 2026): used inside its window, the rider takes orders
    for `free_days` without a deposit, then pays it in `parts` equal parts, one every `every_days`."""
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=80, blank=True, default='')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    free_days = models.PositiveSmallIntegerField(default=30)
    parts = models.PositiveSmallIntegerField(default=5)
    every_days = models.PositiveSmallIntegerField(default=7)
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.code
