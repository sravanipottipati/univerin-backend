"""What a buyer sees about a refund, and the notification sent when it changes.

stage: requested | approved | paid | not_approved | started (automatic refund
for a cancelled online order) | completed
"""
from decimal import Decimal


def _amount(refund):
    d = getattr(refund, 'admin_decision', None)
    if d is not None:
        return d.amount
    if refund.amount_paise:
        return Decimal(refund.amount_paise) / 100
    return None


def buyer_refund_status(order):
    refund = getattr(order, 'refund', None) if hasattr(order, 'refund') else None
    if refund is None:
        return None
    amount = _amount(refund)
    if refund.processing_state != 'not_started':
        stage = 'completed' if refund.processing_state == 'completed' else 'started'
    else:
        stage = {'approved': 'approved', 'rejected': 'not_approved', 'processed': 'paid'}.get(refund.status, 'requested')
    return {
        'stage': stage,
        'amount': str(amount.quantize(Decimal('0.01'))) if amount is not None else None,
        'payment_mode': order.payment_mode,
        'updated_at': refund.updated_at.isoformat() if refund.updated_at else None,
    }


MESSAGES = {
    'approved': ('Refund approved',
                 'Your refund of ₹{amount} for order #{number} is approved. {how}'),
    'not_approved': ('Refund request update',
                     'We could not approve the refund for order #{number}. '
                     'Please contact UNIVERIN support from Help in the app if you have questions.'),
    'paid': ('Refund paid', 'Your refund of ₹{amount} for order #{number} has been paid.'),
}


def notify_buyer_refund(refund, stage):
    """Notification + push to the buyer. Called after an admin decision."""
    from orders.models import Notification
    from orders.push_service import queue_push_notification

    if stage not in MESSAGES:
        return
    order = refund.order
    amount = _amount(refund)
    how = ('It will reach your original payment method in 5–7 working days.'
           if order.payment_mode == 'online' else 'Our team will contact you to send it by UPI.')
    title, text = MESSAGES[stage]
    message = text.format(amount=f'{amount:.0f}' if amount is not None else '', number=order.order_number, how=how)
    n = Notification.objects.create(user=order.buyer, type='refund', title=title, message=message, order=order)
    queue_push_notification(user=order.buyer, title=title, message=message, notification=n)
