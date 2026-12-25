"""Who must pay, how much, and whether a rider may take new orders (founder's document v2.0, sections 2, 6)."""
import random
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import D0, DepositAccount, DepositTransaction

AMOUNT_KEY = 'deposit-amount'
DEFAULT_AMOUNT = Decimal('1000.00')
LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def applies(user):
    """The deposit is switched on for this rider (everyone, or test numbers first)."""
    if getattr(user, 'user_type', '') != 'delivery_partner':
        return False
    return bool(getattr(settings, 'DEPOSIT_ENABLED', False) or
                (user.phone_number or '') in getattr(settings, 'DEPOSIT_TEST_PHONES', ()))


def deposit_amount():
    from adminpanel.models import AdminSetting
    row = AdminSetting.objects.filter(key=AMOUNT_KEY).first()
    try:
        return Decimal(str(row.value['amount'])).quantize(Decimal('0.01')) if row else DEFAULT_AMOUNT
    except Exception:
        return DEFAULT_AMOUNT


def account_for(user, lock=False):
    """The rider's deposit account. Made once, with the amount of that day: a later change of the setting
    does not charge anyone who already has an account (document section 2)."""
    acc, _ = DepositAccount.objects.get_or_create(
        partner=user, defaults={'required_amount': deposit_amount(), 'town': (user.town or '')[:100]})
    return DepositAccount.objects.select_for_update().get(pk=acc.pk) if lock else acc


def status_of(acc):
    if acc.status == DepositAccount.CLOSED:
        return acc.status
    if acc.balance >= acc.required_amount and acc.balance > 0:
        return DepositAccount.PAID
    if acc.waived >= acc.required_amount and acc.adjusted == 0 and acc.collected == 0:
        return DepositAccount.WAIVED          # Phase 2: a waived rider with no loss
    return DepositAccount.TOP_UP if (acc.collected > 0 or acc.waived > 0) else DepositAccount.NOT_PAID


def amount_due(acc):
    return max(D0, acc.required_amount - acc.balance) if status_of(acc) in (DepositAccount.NOT_PAID, DepositAccount.TOP_UP) else D0


def can_take_orders(user):
    """Document section 6. Riders the deposit does not apply to are not affected. An order already
    accepted is never stopped by this: it only decides new offers, going online and taking over."""
    if not applies(user):
        return True
    acc = DepositAccount.objects.filter(partner=user).first()
    return bool(acc) and status_of(acc) in (DepositAccount.PAID, DepositAccount.WAIVED)


BLOCKED = 'Pay your refundable security deposit first. Open Profile → Security deposit.'


def new_reference(now=None):
    now = now or timezone.now()
    return f"DEP-{now:%Y%m%d}-{''.join(random.SystemRandom().choice(LETTERS) for _ in range(6))}"


@transaction.atomic
def add_cash(acc, kind, amount, *, payment_id=None, order_id='', description='', by=''):
    """Adds one ledger line and updates the totals together. `acc` must be locked (select_for_update)."""
    amount = Decimal(amount).quantize(Decimal('0.01'))
    field = {DepositTransaction.COLLECTION: 'collected', DepositTransaction.REPLENISHMENT: 'replenished',
             DepositTransaction.ADJUSTMENT: 'adjusted', DepositTransaction.REFUND: 'refunded'}[kind]
    signed = amount if kind in (DepositTransaction.COLLECTION, DepositTransaction.REPLENISHMENT) else -amount
    acc.balance += signed
    setattr(acc, field, getattr(acc, field) + amount)
    acc.status = status_of(acc)
    acc.save()
    return DepositTransaction.objects.create(account=acc, kind=kind, amount=signed, balance_after=acc.balance,
                                             reference=new_reference(), gateway_payment_id=payment_id,
                                             gateway_order_id=order_id, description=description, created_by=by)
