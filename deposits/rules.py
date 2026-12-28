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


def part_amount(acc):
    return (acc.required_amount / acc.plan_parts).quantize(Decimal('0.01'))


def plan_expected(acc, now=None):
    """How much of the deposit should be paid by now under the founder's code plan (0 in the free month)."""
    if not acc.plan_parts or not acc.plan_starts_at:
        return None
    now = now or timezone.now()
    if now < acc.plan_starts_at:
        return D0
    due_parts = min(acc.plan_parts, 1 + int((now - acc.plan_starts_at).total_seconds() // (86400 * max(1, acc.plan_every_days))))
    return acc.required_amount if due_parts >= acc.plan_parts else part_amount(acc) * due_parts


def plan_next(acc, now=None):
    """(when, amount) of the next part not yet fully paid, or None."""
    if not acc.plan_parts or not acc.plan_starts_at or acc.balance >= acc.required_amount:
        return None
    from datetime import timedelta
    part = part_amount(acc)
    upto = lambda k: acc.required_amount if k >= acc.plan_parts else part * k       # paid by the k-th part
    n = next(k for k in range(1, acc.plan_parts + 1) if acc.balance < upto(k))
    return acc.plan_starts_at + timedelta(days=acc.plan_every_days * (n - 1)), (upto(n) - acc.balance).quantize(Decimal('0.01'))


def status_of(acc, now=None):
    if acc.status == DepositAccount.CLOSED:
        return acc.status
    if acc.balance >= acc.required_amount and acc.balance > 0:
        return DepositAccount.PAID
    expected = plan_expected(acc, now)
    if expected is not None and acc.adjusted == 0:
        return DepositAccount.PLAN if acc.balance >= expected else DepositAccount.PLAN_DUE
    if acc.waived >= acc.required_amount and acc.adjusted == 0 and acc.collected == 0:
        return DepositAccount.WAIVED          # Phase 2: a waived rider with no loss
    return DepositAccount.TOP_UP if (acc.collected > 0 or acc.waived > 0) else DepositAccount.NOT_PAID


def amount_due(acc):
    st = status_of(acc)
    if st == DepositAccount.PLAN_DUE:
        return max(D0, plan_expected(acc) - acc.balance)
    if st == DepositAccount.PLAN:                       # paying the next part early is allowed
        nxt = plan_next(acc)
        return nxt[1] if nxt else D0
    return max(D0, acc.required_amount - acc.balance) if st in (DepositAccount.NOT_PAID, DepositAccount.TOP_UP) else D0


def can_take_orders(user):
    """Document section 6. Riders the deposit does not apply to are not affected. An order already
    accepted is never stopped by this: it only decides new offers, going online and taking over."""
    if not applies(user):
        return True
    acc = DepositAccount.objects.filter(partner=user).first()
    return bool(acc) and status_of(acc) in (DepositAccount.PAID, DepositAccount.WAIVED, DepositAccount.PLAN)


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



def find_coupon(code, now=None):
    from .models import DepositCoupon
    code = ''.join(str(code or '').upper().split())
    if not code:
        return None
    return DepositCoupon.objects.filter(code=code).first()


@transaction.atomic
def apply_coupon(user, code, now=None):
    """The founder's code: no deposit for the free days, then parts. Raises ValueError with words to show."""
    from datetime import timedelta
    now = now or timezone.now()
    c = find_coupon(code)
    if c is None:
        raise ValueError('This code is not valid. Please check it.')
    if not c.is_active or now < c.starts_at or now >= c.ends_at:
        raise ValueError('This code is not active now.')
    if c.max_uses is not None and c.accounts.count() >= c.max_uses:
        raise ValueError('This code has been used by the most riders allowed.')
    if getattr(user, 'user_type', '') != 'delivery_partner':
        raise ValueError('Only delivery partners can use this code.')
    acc = account_for(user, lock=True)
    if acc.coupon_id:
        raise ValueError('You have already used a deposit code.')
    if acc.collected > 0 or acc.balance > 0:
        raise ValueError('Your deposit is already paid, so this code is not needed.')
    acc.coupon, acc.plan_starts_at = c, now + timedelta(days=c.free_days)
    acc.plan_parts, acc.plan_every_days = max(1, c.parts), max(1, c.every_days)
    acc.status = status_of(acc)
    acc.save()
    return acc
