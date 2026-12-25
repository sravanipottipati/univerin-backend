"""Scheduled orders (founder, 25 Dec 2026): order now, delivered at a chosen time.

The buyer pays now (the server checks the payment as always) and picks a 15-minute slot, at least an hour ahead,
today or tomorrow, inside the shop's hours. The shop sees "Scheduled for 1:00 PM" and can accept at once.
The kitchen gets a reminder at the right moment (the time minus cooking and travel time), and the rider search
starts just before the food is ready. A scheduled order the shop has not accepted by its deadline is cancelled
and refunded, like any order not accepted in time. Behind SCHEDULED_ORDERS_ENABLED / SCHEDULED_ORDERS_TEST_PHONES.
"""
import copy
from datetime import datetime, time, timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

SLOT_MINUTES = 15
MIN_AHEAD = 60            # earliest slot: one hour from now
TRAVEL_MINUTES = 15       # pickup to door, a safe guess for a small town
ACCEPT_BEFORE = 45        # the shop must accept at least this long before the time
DISPATCH_BEFORE = 30      # rider search starts this long before the time
DEFAULT_PREP = 20


def enabled_for(user):
    if getattr(settings, 'SCHEDULED_ORDERS_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'SCHEDULED_ORDERS_TEST_PHONES', ()))


def _open_at(vendor, at):
    """Inside the shop's hours at that time (the Open switch is about now, so it is not used here)."""
    from vendors.hours import status
    v = copy.copy(vendor)
    v.is_open = True
    return status(v, at=at)['open']


def slots(vendor, now=None):
    """Every free 15-minute slot from an hour ahead to the end of tomorrow, as local datetimes."""
    now = timezone.localtime(now or timezone.now())
    start = now + timedelta(minutes=MIN_AHEAD)
    start = start.replace(second=0, microsecond=0) + timedelta(minutes=(-start.minute) % SLOT_MINUTES)
    end = timezone.make_aware(datetime.combine(now.date() + timedelta(days=1), time(23, 59)), now.tzinfo)
    out, t = [], start
    while t <= end:
        if _open_at(vendor, t) and _open_at(vendor, t - timedelta(minutes=prep_minutes(vendor) + TRAVEL_MINUTES)):
            out.append(t)
        t += timedelta(minutes=SLOT_MINUTES)
    return out


def check(vendor, value, now=None):
    """The buyer's chosen time -> an aware datetime, or ValueError with words to show."""
    when = parse_datetime(str(value or ''))
    if when is None:
        raise ValueError('Please choose a delivery time.')
    if timezone.is_naive(when):
        when = timezone.make_aware(when, timezone.get_current_timezone())
    when = timezone.localtime(when).replace(second=0, microsecond=0)
    if when not in slots(vendor, now):
        raise ValueError('This time is not available. Please choose another time.')
    return when


def prep_minutes(vendor):
    return int(getattr(vendor, 'avg_prep_minutes', 0) or DEFAULT_PREP)


def cook_at(order):
    """When the kitchen should start."""
    if not order.scheduled_for:
        return None
    return order.scheduled_for - timedelta(minutes=prep_minutes(order.vendor) + TRAVEL_MINUTES)


def accept_by(order):
    return order.scheduled_for - timedelta(minutes=ACCEPT_BEFORE) if order.scheduled_for else None


def dispatch_from(order):
    return order.scheduled_for - timedelta(minutes=DISPATCH_BEFORE) if order.scheduled_for else None


def too_early_to_dispatch(order, now=None):
    return bool(order.scheduled_for) and (now or timezone.now()) < dispatch_from(order)


def cancel_missed(now=None):
    """Scheduled orders the shop did not accept by their deadline: cancel and refund."""
    from orders.models import Order
    from orders.refund_service import RefundError, refund_words, transition_order_with_refund
    from orders.views import create_notification
    now = now or timezone.now()
    due = list(Order.objects.filter(status='placed', scheduled_for__isnull=False,
                                    scheduled_for__lte=now + timedelta(minutes=ACCEPT_BEFORE)).values_list('id', flat=True)[:50])
    done = 0
    for order_id in due:
        try:
            order = transition_order_with_refund(order_id, target_status='cancelled', reason='Restaurant did not accept the scheduled order in time')
        except (RefundError, Order.DoesNotExist):
            continue
        done += 1
        create_notification(user=order.buyer, notif_type='order_cancelled', title='Scheduled order cancelled, sorry',
                            message=f'{order.vendor.shop_name} did not confirm your scheduled order, so we cancelled it. '
                                    f'Your {refund_words(order)} has started and reaches your payment method in 5–7 working days.',
                            order=order)
        create_notification(user=order.vendor.user, notif_type='order_cancelled', title='Scheduled order cancelled',
                            message=f'Order #{order.order_number} was cancelled because it was not accepted in time.', order=order)
    return done


def remind_kitchens(now=None):
    """'Start cooking now' for accepted scheduled orders whose cooking time has come. Sent once."""
    from orders.models import Order
    from orders.views import create_notification
    now = now or timezone.now()
    sent = 0
    for order in Order.objects.filter(status__in=['accepted', 'preparing'], scheduled_for__isnull=False,
                                      scheduled_reminded_at__isnull=True, scheduled_for__gte=now - timedelta(hours=2)).select_related('vendor', 'vendor__user')[:100]:
        if cook_at(order) > now:
            continue
        if Order.objects.filter(pk=order.pk, scheduled_reminded_at__isnull=True).update(scheduled_reminded_at=now):
            create_notification(user=order.vendor.user, notif_type='new_order', title='Start cooking now',
                                message=f'Scheduled order #{order.order_number} must reach the customer at '
                                        f'{timezone.localtime(order.scheduled_for).strftime("%I:%M %p").lstrip("0")}. Please start cooking.',
                                order=order)
            sent += 1
    return sent


def order_json(order):
    """Extra fields for the app, the website and the seller screens."""
    if not order.scheduled_for:
        return {'scheduled_for': None}
    loc = timezone.localtime
    return {'scheduled_for': loc(order.scheduled_for).isoformat(), 'cook_at': loc(cook_at(order)).isoformat(),
            'accept_by': loc(accept_by(order)).isoformat(), 'time': loc(order.scheduled_for).strftime('%I:%M %p').lstrip('0'),
            'day': 'today' if loc(order.scheduled_for).date() == loc().date() else loc(order.scheduled_for).strftime('%a %d %b')}


from rest_framework.permissions import IsAuthenticated  # noqa: E402
from rest_framework.response import Response  # noqa: E402
from rest_framework.views import APIView  # noqa: E402


class ScheduleSlotsView(APIView):
    """GET /api/orders/schedule/<vendor_id>/ -> {"enabled": bool, "slots": [{"at": iso, "day": "today"|"tomorrow", "time": "1:00 PM"}]}"""
    permission_classes = [IsAuthenticated]

    def get(self, request, vendor_id):
        from vendors.models import Vendor
        if not enabled_for(request.user):
            return Response({'enabled': False, 'slots': []})
        vendor = Vendor.objects.filter(id=vendor_id, status='approved', is_visible=True).first()
        if vendor is None:
            return Response({'error': 'Shop not found'}, status=404)
        today = timezone.localtime().date()
        return Response({'enabled': True, 'slots': [
            {'at': t.isoformat(), 'day': 'today' if t.date() == today else 'tomorrow', 'time': t.strftime('%I:%M %p').lstrip('0')}
            for t in slots(vendor)]})
