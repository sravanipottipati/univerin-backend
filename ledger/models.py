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
