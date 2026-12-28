"""Deposit payments through Razorpay (document section 3.3). The app only starts the payment; the server
decides it is paid, by asking Razorpay itself (after the app's callback, after the webhook, or when the app
opens again after losing the network). The same payment is counted once, whichever arrives first."""
import logging

from django.db import transaction
from django.utils import timezone

from .models import DepositAccount, DepositPayment, DepositTransaction
from .rules import account_for, add_cash, amount_due

logger = logging.getLogger(__name__)
REUSE_MINUTES = 30


class PayProblem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def client():
    from orders.payment_views import get_razorpay_client
    return get_razorpay_client()


def start(user):
    """A Razorpay order for what the rider owes now. Asking again within 30 minutes gives the same order."""
    with transaction.atomic():
        acc = account_for(user, lock=True)
        due = amount_due(acc)
        if due <= 0:
            raise PayProblem('Your security deposit is already paid.', 409)
        # Parts of the founder's-code plan are still the deposit itself, not a top-up after a loss.
        purpose = DepositPayment.TOP_UP if acc.collected > 0 and not (acc.plan_parts and acc.adjusted == 0) else DepositPayment.INITIAL
        open_one = acc.payments.filter(status=DepositPayment.CREATED, amount=due, purpose=purpose,
                                       created_at__gte=timezone.now() - timezone.timedelta(minutes=REUSE_MINUTES)).first()
        if open_one:
            return open_one
        try:
            r = client().order.create({'amount': int(due * 100), 'currency': 'INR', 'receipt': f'dep-{acc.pk}-{timezone.now():%H%M%S}',
                                       'payment_capture': 1,
                                       'notes': {'purpose': 'rider_deposit', 'kind': purpose, 'partner': str(user.phone_number)}})
        except Exception:
            logger.exception('Razorpay order for a deposit failed')
            raise PayProblem('Payment could not start. Please try again in a minute.', 503)
        return DepositPayment.objects.create(account=acc, purpose=purpose, amount=due, razorpay_order_id=r['id'])


def captured_payment_id(payment):
    """The captured payment of this Razorpay order, as Razorpay reports it; None if nothing is paid yet."""
    rid = payment.razorpay_order_id
    try:
        c = client()
        remote, result = c.order.fetch(rid), c.order.payments(rid)
    except Exception:
        logger.exception('Unable to check a deposit payment')
        raise PayProblem('Could not check the payment right now. Do not pay again; we will check it shortly.', 503)
    items = result.get('items', [])
    if remote.get('id') != rid or remote.get('currency') != 'INR' or int(remote.get('amount', -1)) != payment.amount_paise:
        raise PayProblem('Payment details do not match. Please contact support.', 409)
    captured = [p for p in items if p.get('status') == 'captured' and p.get('order_id') == rid
                and int(p.get('amount', -1)) == payment.amount_paise and p.get('currency') == 'INR']
    if len(captured) > 1:
        logger.error('More than one captured payment for deposit order %s', rid)   # support refunds the extra one
    return captured[0]['id'] if captured else None


def settle(payment):
    """Records the payment if Razorpay says it is captured. Safe to call any number of times."""
    if payment.status == DepositPayment.PAID:
        return payment
    pid = captured_payment_id(payment)
    if not pid:
        return payment
    with transaction.atomic():
        p = DepositPayment.objects.select_for_update().get(pk=payment.pk)
        if p.status == DepositPayment.PAID or DepositTransaction.objects.filter(gateway_payment_id=pid).exists():
            return p
        acc = DepositAccount.objects.select_for_update().get(pk=p.account_id)
        kind = DepositTransaction.COLLECTION if p.purpose == DepositPayment.INITIAL else DepositTransaction.REPLENISHMENT
        line = add_cash(acc, kind, p.amount, payment_id=pid, order_id=p.razorpay_order_id,
                        description='Security deposit paid online' if kind == DepositTransaction.COLLECTION else 'Top-up paid online',
                        by=acc.partner.phone_number or '')
        p.status, p.razorpay_payment_id, p.paid_at = DepositPayment.PAID, pid, timezone.now()
        p.save(update_fields=['status', 'razorpay_payment_id', 'paid_at'])
        transaction.on_commit(lambda: notify_paid(acc, line))
    return p


def notify_paid(acc, line):
    from orders.views import create_notification
    create_notification(acc.partner, 'settlement', 'Security deposit received',
                        f'We received your refundable security deposit of ₹{line.amount:,.0f}. Receipt {line.reference}. '
                        'You can now go online and take orders.')
