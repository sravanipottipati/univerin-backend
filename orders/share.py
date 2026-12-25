"""Share live tracking with family (founder, 25 Dec 2026: people in other cities order for their family).

The buyer gets a link (univerin.in/t/<token>) to send on WhatsApp. The page shows the shop, the steps, the time
left, why it is late, the rider on the map and, once the food is picked up, the delivery code, so the family can
receive the food without the app. It never shows prices, phone numbers, the buyer or the payment. The link stops
working 3 hours after the order ends. Behind SHARE_TRACKING_ENABLED / SHARE_TRACKING_TEST_PHONES.
"""
import secrets
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .models import Order, OrderShare

SITE = 'https://univerin.in'
AFTER_END = timedelta(hours=3)


def enabled_for(user):
    if getattr(settings, 'SHARE_TRACKING_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'SHARE_TRACKING_TEST_PHONES', ()))


def ended_at(order):
    if order.status == 'delivered' or order.dp_status == 'delivered':
        return order.delivered_at or order.updated_at
    if order.status in ('cancelled', 'rejected'):
        return order.closed_at or order.updated_at
    return None


class ShareOrderView(APIView):
    """POST /api/orders/<id>/share/ -> {"url": ..., "token": ...} (the buyer's own order only)."""
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        if not enabled_for(request.user):
            return Response({'error': 'Sharing is not open yet.'}, status=403)
        order = Order.objects.filter(id=order_id, buyer=request.user).first()
        if order is None:
            return Response({'error': 'Order not found'}, status=404)
        end = ended_at(order)
        if end and timezone.now() > end + AFTER_END:
            return Response({'error': 'This order has finished.'}, status=400)
        share, _ = OrderShare.objects.get_or_create(order=order, defaults={'token': secrets.token_urlsafe(16)[:22]})
        return Response({'token': share.token, 'url': f'{SITE}/t/{share.token}'})


class ShareThrottle(AnonRateThrottle):
    rate = '120/hour'


class SharedTrackingView(APIView):
    """GET /api/orders/track/<token>/ — public, for the family."""
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ShareThrottle]

    def get(self, request, token):
        share = OrderShare.objects.select_related('order', 'order__vendor', 'order__delivery_partner').filter(token=token).first()
        if share is None:
            return Response({'error': 'This link is not valid.'}, status=404)
        o = share.order
        end = ended_at(o)
        if end and timezone.now() > end + AFTER_END:
            return Response({'error': 'This order has finished.', 'finished': True}, status=410)
        from .eta import estimate
        from .late import delay
        from .schedule import order_json
        num = lambda v: float(v) if v is not None else None
        rider = None
        if o.delivery_partner_id and o.dp_status in ('accepted', 'arrived_at_shop', 'picked_up', 'arrived_at_buyer'):
            from .eta import partner_location
            lat, lng = partner_location(o.delivery_partner)
            if lat is not None:
                rider = {'lat': num(lat), 'lng': num(lng)}
        picked = o.dp_status in ('picked_up', 'arrived_at_buyer')
        return Response({
            'shop_name': o.vendor.shop_name, 'order_number': o.order_number, 'status': o.status, 'dp_status': o.dp_status,
            'receiver_name': o.receiver_name, 'created_at': o.created_at.isoformat(),
            'items': [{'name': i.product.name if i.product_id else '', 'quantity': i.quantity} for i in o.items.all()],
            'eta': estimate(o), 'delay': delay(o), 'schedule': order_json(o),
            'delivery_code': o.delivery_otp if picked else None,
            'shop_point': {'lat': num(o.vendor.latitude), 'lng': num(o.vendor.longitude)},
            'home_point': {'lat': num(o.delivery_latitude), 'lng': num(o.delivery_longitude)},
            'rider': rider,
        })
