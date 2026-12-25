"""'Your usual' (founder, 25 Dec 2026): the food a buyer usually orders at this time, ready in one tap.

Learns from the buyer's own delivered orders: the same shop and the same items, ordered again and again, on this
day of the week or around this hour. Shows nothing for a closed shop or food that cannot be ordered now (the same
checks as Order again). Behind USUAL_ENABLED, or USUAL_TEST_PHONES for chosen buyers.
"""
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from vendors.hours import status as shop_status
from vendors.image_url import https_image_url

from .again import item_name, orders_of, ready_line

LOOK_BACK = 60          # delivered orders looked at
MIN_TIMES = 2           # the same food at least twice before we call it "usual"
DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


def enabled_for(user):
    if getattr(settings, 'USUAL_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'USUAL_TEST_PHONES', ()))


def hour_gap(a, b):
    d = abs(a - b) % 24
    return min(d, 24 - d)


def when_text(day_hits, hour_hits, times, weekday, slot):
    if day_hits >= 2 and day_hits * 2 >= times:
        return f'You often order this on {DAYS[weekday]}s'
    if hour_hits >= 2:
        return f'You often order this around {slot}'
    return f'You have ordered this {times} times'


def suggestions(user, now=None, limit=3):
    now = timezone.localtime(now or timezone.now())
    groups = defaultdict(list)
    for order in orders_of(user)[:LOOK_BACK]:
        key = (order.vendor_id, frozenset((i.product_id, i.variant_id) for i in order.items.all()))
        groups[key].append(order)
    slot = now.strftime('%I %p').lstrip('0')
    out = []
    for (_, _), orders in groups.items():
        if len(orders) < MIN_TIMES:
            continue
        times = len(orders)
        local = [timezone.localtime(o.created_at) for o in orders]
        day_hits = sum(1 for t in local if t.weekday() == now.weekday())
        hour_hits = sum(1 for t in local if hour_gap(t.hour, now.hour) <= 1)
        days_ago = max(0, (now - local[0]).days)
        # More often, at this hour, on this day, and recently = higher.
        points = times + 3 * hour_hits + 2 * day_hits - min(days_ago, 60) / 15
        if hour_hits == 0 and day_hits == 0 and times < 4:
            continue                                     # not their habit at this time
        latest = orders[0]
        out.append((points, latest, times, day_hits, hour_hits))
    out.sort(key=lambda x: -x[0])

    from billing.choice import Pricer
    pricer, rows = Pricer(user), []
    for points, order, times, day_hits, hour_hits in out:
        open_now = shop_status(order.vendor)
        if not open_now['open']:
            continue
        items = list(order.items.all())
        ready = [(i, line) for i in items for line in [ready_line(i, order.vendor)] if line]
        if not ready or len(ready) < len(items):
            continue                                     # only suggest what can be ordered exactly the same
        rows.append({
            'order_id': str(order.id), 'vendor_id': str(order.vendor_id), 'shop_name': order.vendor.shop_name,
            'items': [{'name': item_name(i), 'quantity': i.quantity} for i, _ in ready],
            'image': next((https_image_url(i.product.image) for i, _ in ready if i.product.image), None),
            'food_total': str(sum((Decimal(pricer.price(order.vendor, str(line[0]))) * i.quantity for i, line in ready), Decimal('0'))),
            'times': times, 'why': when_text(day_hits, hour_hits, times, now.weekday(), slot),
            # For the app's own words (Telugu): kind = day | hour | times.
            'why_kind': 'day' if day_hits >= 2 and day_hits * 2 >= times else 'hour' if hour_hits >= 2 else 'times',
            'why_day': DAYS[now.weekday()], 'why_time': slot,
        })
        if len(rows) == limit:
            break
    return rows


class UsualView(APIView):
    """GET /api/orders/usual/ -> {"enabled": bool, "usual": [...]}; empty when off or nothing fits now."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not enabled_for(request.user):
            return Response({'enabled': False, 'usual': []})
        return Response({'enabled': True, 'usual': suggestions(request.user)})
