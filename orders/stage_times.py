"""Stamp the time of each order stage once, whichever code path changed it.

Status changes happen in several views and services, so Order.save() calls
stamps_due() and writes the times in the same database write. A stamp is
never overwritten. (Queryset .update() calls bypass save(); none of them
change an order's status.)
"""
from django.utils import timezone

STATUS_STAMPS = {'accepted': 'accepted_at', 'preparing': 'accepted_at', 'dispatched': 'picked_up_at',
                 'delivered': 'delivered_at', 'cancelled': 'closed_at', 'rejected': 'closed_at'}
DP_STAMPS = {'accepted': 'partner_assigned_at', 'arrived_at_shop': 'partner_assigned_at',
             'picked_up': 'picked_up_at', 'arrived_at_buyer': 'picked_up_at', 'delivered': 'delivered_at'}


def stamps_due(order):
    """Set the empty stage times that the order's current status implies; return their field names."""
    fields = {STATUS_STAMPS.get(order.status), DP_STAMPS.get(order.dp_status)}
    fields.discard(None)
    if order.status in ('preparing', 'dispatched', 'delivered') or order.dp_status in ('picked_up', 'arrived_at_buyer', 'delivered'):
        fields.add('accepted_at')  # a later stage means it was accepted
    due = [f for f in sorted(fields) if getattr(order, f, None) is None]
    now = timezone.now()
    for f in due:
        setattr(order, f, now)
    return due
