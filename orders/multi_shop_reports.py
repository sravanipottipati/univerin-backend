"""The platform fee of multi-shop payments, for reports, bills and the admin page.

A normal order carries its own platform fee. A multi-shop payment has one fee for
all its orders, kept on the checkout. In reports it is counted once, with the first
order that was not cancelled. When every shop was cancelled the fee was returned,
so it is not counted at all (a cancelled normal order is not counted either).
"""
from decimal import Decimal

from orders.models import MultiShopCheckout, Order
from orders.multi_shop_payment import CLOSED, overall_status


def kept_platform_fees(orders):
    """{order id: (platform fee, GST)} for the orders in this queryset that carry a fee."""
    ids = set(orders.filter(multi_checkout__isnull=False).exclude(status__in=CLOSED)
              .order_by().values_list('multi_checkout_id', flat=True))
    if not ids:
        return {}
    first = {}
    for order_id, checkout_id in (Order.objects.filter(multi_checkout_id__in=ids).exclude(status__in=CLOSED)
                                  .order_by('created_at', 'id').values_list('id', 'multi_checkout_id')):
        first.setdefault(checkout_id, order_id)
    # Only the carriers inside this queryset, so a town or date filter never counts a fee twice.
    inside = set(orders.filter(id__in=first.values()).order_by().values_list('id', flat=True))
    return {first[c.id]: (c.platform_fee, c.platform_gst)
            for c in MultiShopCheckout.objects.filter(id__in=ids) if first[c.id] in inside}


def admin_json(order, visible, refund_info):
    """The whole payment of a multi-shop order, for the admin order page.

    `visible` is the orders this admin may see; orders of other towns are only counted.
    """
    from adminpanel.dashboard import money
    if not order.multi_checkout_id:
        return None
    checkout = order.multi_checkout
    everyone = list(checkout.orders.order_by('created_at', 'id'))
    mine = list(visible.filter(multi_checkout=checkout).select_related('refund__admin_decision').order_by('created_at', 'id'))
    return {
        'id': str(checkout.id), 'status': overall_status(checkout, everyone), 'created_at': checkout.created_at.isoformat(),
        'total': money(Decimal(checkout.amount_paise) / 100), 'platform_fee': money(checkout.platform_fee),
        'platform_gst': money(checkout.platform_gst), 'platform_fee_returned': checkout.platform_fee_returned,
        'razorpay_payment_id': checkout.razorpay_payment_id or '',
        'hidden_orders': len(everyone) - len(mine),
        'orders': [{'id': str(o.id), 'order_number': o.order_number, 'shop': o.vendor.shop_name, 'town': o.vendor.town,
                    'status': o.status, 'total': money(o.total_amount),
                    'refund': refund_info(o.refund) if hasattr(o, 'refund') else None} for o in mine],
    }
