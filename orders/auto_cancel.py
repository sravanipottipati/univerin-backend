"""Cancel orders a restaurant has not accepted in time (founder, 11 Dec 2026:
"Yes, cancel order and refund to buyer").

Online orders get a full refund reserved, exactly like a buyer cancelling;
Razorpay pays it out through the normal refund worker. Buyer and restaurant
are both notified. Runs inside the delivery-offer worker every 30 seconds and
as `python manage.py cancel_unaccepted_orders`.
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from orders.models import Order
from orders.refund_service import RefundError, refund_words, transition_order_with_refund

REASON = 'Restaurant did not accept the order in time'


def minutes_allowed():
    return int(getattr(settings, 'AUTO_CANCEL_UNACCEPTED_MINUTES', 10))


def cancel_unaccepted_orders(now=None):
    """Returns the number of orders cancelled."""
    from orders.views import create_notification

    now = now or timezone.now()
    cutoff = now - timedelta(minutes=minutes_allowed())
    # Scheduled orders have their own deadline (orders/schedule.py).
    due = list(Order.objects.filter(status='placed', created_at__lte=cutoff, scheduled_for__isnull=True).values_list('id', flat=True)[:50])
    done = 0
    for order_id in due:
        try:
            order = transition_order_with_refund(order_id, target_status='cancelled', reason=REASON)
        except (RefundError, Order.DoesNotExist):
            continue  # accepted meanwhile, or a refund needs a person to look (shown in admin alerts)
        done += 1
        online = order.payment_mode == 'online'
        create_notification(
            user=order.buyer, notif_type='order_cancelled', title='Order cancelled, sorry',
            message=(f'{order.vendor.shop_name} could not accept your order in time, so we cancelled it.'
                     + (f' Your {refund_words(order)} has started and reaches your payment method in 5–7 working days.' if online else '')),
            order=order)
        create_notification(
            user=order.vendor.user, notif_type='order_cancelled', title='Order cancelled: not accepted in time',
            message=f'Order #{order.order_number} was cancelled because it was not accepted within {minutes_allowed()} minutes.',
            order=order)
    return done
