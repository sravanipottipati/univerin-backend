"""Buyer cancellation (rules approved by the founder, 15 Dec 2026).

free     waiting for the restaurant: cancel with one confirmation.
otp      accepted, cooking not started: cancel with an OTP sent to the buyer's phone.
support  cooking started (or the food is already due): only through support.
In the first two cases an online payment is refunded in full, platform fee included.
"""
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from orders.models import Order, OrderCancelOtp
from orders.refund_service import RefundError, refund_words, transition_order_with_refund

OTP_MINUTES = 10
RESEND_SECONDS = 30
MAX_SENDS = 5
MAX_ATTEMPTS = 5
PICKED_UP = ('picked_up', 'arrived_at_buyer', 'delivered')


class CancelError(Exception):
    def __init__(self, message, status=409, **extra):
        super().__init__(message)
        self.status, self.extra = status, extra


def cancel_mode(order, now=None):
    if order.status == 'placed':
        return 'free'
    if order.status == 'accepted' and order.dp_status not in PICKED_UP:
        # A seller may forget "Start preparing": once the food is due, treat it as cooked.
        due = order.ready_at and order.ready_at <= (now or timezone.now())
        return 'support' if due else 'otp'
    if order.status in ('accepted', 'preparing', 'dispatched'):
        return 'support'
    return None


def _refuse(mode):
    if mode == 'support':
        raise CancelError('Cooking has started, so this order can be cancelled only through UNIVERIN support.', cancel_mode=mode)
    raise CancelError('This order can no longer be cancelled.', cancel_mode=mode)


def send_cancel_otp(order_id, buyer):
    from users.models import PasswordResetOTP
    from users.sms import send_otp_sms
    now = timezone.now()
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id, buyer=buyer)
        mode = cancel_mode(order, now)
        if mode != 'otp':
            if mode == 'free':
                raise CancelError('No OTP is needed for this order.', cancel_mode=mode)
            _refuse(mode)
        row, _ = OrderCancelOtp.objects.get_or_create(order=order, defaults={'code': '', 'expires_at': now})
        if row.sent_at and now - row.sent_at < timedelta(seconds=RESEND_SECONDS):
            raise CancelError('Please wait a few seconds before asking for another OTP.', 429)
        if row.sends >= MAX_SENDS:
            raise CancelError('Too many OTP requests. Please contact UNIVERIN support.', 429)
        row.code, row.attempts = PasswordResetOTP.generate_otp(), 0
        row.expires_at, row.sent_at, row.sends = now + timedelta(minutes=OTP_MINUTES), now, row.sends + 1
        row.save()
    if not send_otp_sms(buyer.phone_number, row.code):
        OrderCancelOtp.objects.filter(pk=row.pk).update(sent_at=None)   # allow an immediate retry
        raise CancelError('Could not send the OTP. Please try again.', 503)
    return buyer.phone_number[-4:]


def _check_otp(order, otp, now):
    """Error text, or None when correct. Saves the attempt, so the caller must not roll back."""
    row = OrderCancelOtp.objects.select_for_update().filter(order=order).first()
    if row is None or not row.code or row.expires_at <= now:
        return 'The OTP has expired. Please ask for a new one.'
    if row.attempts >= MAX_ATTEMPTS:
        return 'Too many wrong OTPs. Please ask for a new one.'
    if not secrets.compare_digest(row.code.encode(), str(otp or '').strip().encode()):
        row.attempts += 1
        row.save(update_fields=['attempts'])
        return 'Incorrect OTP. Please check and try again.'
    row.code = ''
    row.save(update_fields=['code'])
    return None


def cancel_by_buyer(order_id, buyer, otp=None):
    from orders.views import create_notification
    from wallet.models import WalletTransaction
    now = timezone.now()
    partner, problem = None, None
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id, buyer=buyer)
        mode = cancel_mode(order, now)
        if mode not in ('free', 'otp'):
            _refuse(mode)
        if mode == 'otp':
            if not otp:
                raise CancelError('The restaurant has accepted this order. Confirm with the OTP.', otp_required=True, cancel_mode=mode)
            problem = _check_otp(order, otp, now)
        if not problem:
            partner = order.delivery_partner
            try:
                order = transition_order_with_refund(order.pk, target_status='cancelled', allow_accepted=mode == 'otp')
            except RefundError as exc:
                raise CancelError(str(exc))
            if mode == 'otp':
                # Free the delivery partner and drop the fee noted when the restaurant accepted.
                order.delivery_offers.filter(status='pending').update(status='cancelled', responded_at=now)
                order.delivery_partner, order.dp_status = None, 'unassigned'
                order.save(update_fields=['delivery_partner', 'dp_status', 'updated_at'])
                WalletTransaction.objects.filter(order=order, status='pending').delete()
    if problem:
        raise CancelError(problem, 400)

    number = order.order_number
    refund = f' Your {refund_words(order)} reaches your payment method in 5–7 working days.' if order.payment_mode == 'online' else ''
    for user, title, message in (
        (order.vendor.user, 'Order cancelled ❌', f'Order #{number} was cancelled by the customer. Please do not prepare it.'),
        (buyer, 'Order cancelled', f'Your order from {order.vendor.shop_name} is cancelled.{refund}'),
        (partner, 'Delivery cancelled', f'Order #{number} was cancelled by the customer. You are free for the next order.'),
    ):
        if user is not None:
            create_notification(user=user, notif_type='order_cancelled', title=title, message=message, order=order)
    return order
