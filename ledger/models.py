"""Double-entry accounting ledger (founder's finance document, Phase 1 Part B, 1 Jan 2027).

One central engine: every money event (a delivered order, a settlement payment, a reversal) is one
JournalEntry whose lines always balance (debits = credits). Posted entries are never edited or
deleted; a correction is a reversal entry that points to the original. Each entry has a unique
`ref` (idempotency key), so the same event can never be counted twice.
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class Account(models.Model):
    ASSET, LIABILITY, REVENUE, EXPENSE, EQUITY = 'asset', 'liability', 'revenue', 'expense', 'equity'
    KINDS = ((ASSET, 'Asset'), (LIABILITY, 'Liability'), (REVENUE, 'Revenue'), (EXPENSE, 'Expense'), (EQUITY, 'Equity'))
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=KINDS)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} {self.name}'


class JournalEntry(models.Model):
    ref = models.CharField(max_length=120, unique=True)          # idempotency key, e.g. order:<id>:delivered
    date = models.DateField()
    source = models.CharField(max_length=30)                     # order / settlement / reversal / manual
    description = models.CharField(max_length=300)
    order = models.ForeignKey('orders.Order', null=True, blank=True, on_delete=models.PROTECT, related_name='journal_entries')
    town = models.CharField(max_length=100, blank=True, default='')
    reversal_of = models.OneToOneField('self', null=True, blank=True, on_delete=models.PROTECT, related_name='reversed_by')
    rules_version = models.CharField(max_length=40, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']
        indexes = [models.Index(fields=['date']), models.Index(fields=['source'])]

    def delete(self, *args, **kwargs):
        raise ValidationError('Posted journal entries are never deleted. Post a reversal instead.')

    def __str__(self):
        return f'{self.date} {self.ref}'


class JournalLine(models.Model):
    PARTIES = (('', 'None'), ('restaurant', 'Restaurant'), ('rider', 'Delivery partner'), ('buyer', 'Buyer'))
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name='lines')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='lines')
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    party_type = models.CharField(max_length=12, choices=PARTIES, blank=True, default='')
    party_id = models.CharField(max_length=64, blank=True, default='', db_index=True)
    memo = models.CharField(max_length=200, blank=True, default='')
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [models.Index(fields=['party_type', 'party_id'])]

    def delete(self, *args, **kwargs):
        raise ValidationError('Posted journal lines are never deleted.')


class TaxLine(models.Model):
    """One GST line of an order (document 8.2): what was supplied, under which section, at which rate.
    A credit note is a line with negative values pointing to the original (never an edit)."""
    KINDS = (('restaurant', 'Restaurant service'), ('delivery', 'Delivery service'),
             ('platform_fee', 'Platform fee (UNIVERIN)'), ('commission', 'Commission to restaurant (UNIVERIN)'),
             ('margin', 'Markup margin (UNIVERIN)'))
    order = models.ForeignKey('orders.Order', on_delete=models.PROTECT, related_name='tax_lines')
    date = models.DateField(db_index=True)
    kind = models.CharField(max_length=16, choices=KINDS)
    section = models.CharField(max_length=12)                    # '9(5)' or 'forward'
    sac = models.CharField(max_length=8, blank=True, default='')
    rate = models.DecimalField(max_digits=6, decimal_places=3)
    taxable_value = models.DecimalField(max_digits=14, decimal_places=2)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    place_of_supply = models.CharField(max_length=60, blank=True, default='')
    invoice_number = models.CharField(max_length=60, blank=True, default='')
    is_credit_note = models.BooleanField(default=False)
    credit_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='credits')
    rules_version = models.CharField(max_length=40, blank=True, default='')
    town = models.CharField(max_length=100, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def delete(self, *args, **kwargs):
        raise ValidationError('Tax lines are never deleted. Issue a credit note instead.')


class TaxPeriod(models.Model):
    """A month whose GST is filed: once locked, nothing new is dated in it (it goes to the next open month)."""
    month = models.CharField(max_length=7, unique=True)          # 2027-01
    locked = models.BooleanField(default=False)
    locked_by = models.CharField(max_length=200, blank=True, default='')
    locked_at = models.DateTimeField(null=True, blank=True)


class GatewayRow(models.Model):
    """One row of Razorpay's settlement report (Phase 3): a payment or refund, its fee and GST, and the
    settlement (with bank UTR) it was paid out in. Uploaded as a CSV; matched to orders."""
    key = models.CharField(max_length=120, unique=True)          # entity id + type
    entity_id = models.CharField(max_length=60, db_index=True)   # pay_... / rfnd_...
    kind = models.CharField(max_length=20)                       # payment / refund / adjustment
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    fee = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    tax = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    settlement_id = models.CharField(max_length=60, blank=True, default='', db_index=True)
    utr = models.CharField(max_length=60, blank=True, default='', db_index=True)
    settled_at = models.DateField(null=True, blank=True)
    orders = models.JSONField(default=list, blank=True)           # order numbers this payment paid for
    matched = models.BooleanField(default=False)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.CharField(max_length=200, blank=True, default='')


class BankRow(models.Model):
    """One line of a bank statement (Phase 3 bank reconciliation), matched by UTR / reference."""
    key = models.CharField(max_length=200, unique=True)
    date = models.DateField()
    description = models.CharField(max_length=300, blank=True, default='')
    reference = models.CharField(max_length=100, blank=True, default='', db_index=True)
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    matched_to = models.CharField(max_length=200, blank=True, default='')
    uploaded_at = models.DateTimeField(auto_now_add=True)


class Expense(models.Model):
    """A business expense (finance document 14). Maker-checker: one admin adds it, another approves it;
    only an approved expense can be marked paid, and paying posts it to the ledger once."""
    CATEGORIES = (
        ('advertising', 'Advertising', '5430'), ('social_media', 'Social media campaigns', '5430'),
        ('referral_rewards', 'Referral rewards', '5200'), ('rider_incentives', 'Rider incentives', '5120'),
        ('restaurant_acquisition', 'Restaurant acquisition', '5410'), ('salaries', 'Staff salaries', '5400'),
        ('town_managers', 'Town managers', '5410'), ('office', 'Office expenses', '5900'),
        ('technology', 'Technology and hosting', '5420'), ('software', 'Software subscriptions', '5420'),
        ('gateway', 'Payment gateway charges', '5300'), ('bank_charges', 'Bank charges', '5450'),
        ('legal', 'Legal and compliance', '5900'), ('travel', 'Travel', '5900'),
        ('refund_compensation', 'Refund compensation', '5440'), ('support', 'Customer support', '5900'),
        ('misc', 'Miscellaneous', '5900'),
    )
    STATUSES = (('waiting', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('paid', 'Paid'))
    date = models.DateField()
    category = models.CharField(max_length=30, choices=[(k, n) for k, n, _ in CATEGORIES])
    payee = models.CharField(max_length=200)
    payee_gstin = models.CharField(max_length=15, blank=True, default='')      # blank = unregistered supplier
    description = models.CharField(max_length=300)
    amount = models.DecimalField(max_digits=14, decimal_places=2)              # before GST
    gst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0'))
    itc_eligible = models.BooleanField(default=False)
    bill_photo = models.ImageField(upload_to='expense_bills/', blank=True, null=True)
    payment_method = models.CharField(max_length=20, blank=True, default='bank')   # bank / upi / cash
    town = models.CharField(max_length=100, blank=True, default='')                # cost centre
    status = models.CharField(max_length=10, choices=STATUSES, default='waiting')
    created_by = models.CharField(max_length=200)
    decided_by = models.CharField(max_length=200, blank=True, default='')
    decision_note = models.CharField(max_length=300, blank=True, default='')
    paid_reference = models.CharField(max_length=100, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-id']

    def account_code(self):
        return {k: c for k, _, c in self.CATEGORIES}[self.category]
