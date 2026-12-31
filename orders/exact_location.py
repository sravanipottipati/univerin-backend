"""Rider saves the exact location at the door (founder, 31 Dec 2026).

The delivery partner stands at the customer's door and taps "Save exact location here". The phone's GPS
point goes into the customer's saved address (marked as saved by the rider), so every next order from that
address comes to the right door. The order's own record is not changed.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import status as http_status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order

ALLOWED = ('picked_up', 'arrived_at_buyer', 'delivered')
AFTER_DELIVERY = timedelta(hours=2)


class DPExactLocationView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        from users.models import Address
        from .dp_views import _is_dp
        if not _is_dp(request):
            return Response({'error': 'Not a delivery partner account'}, status=http_status.HTTP_403_FORBIDDEN)
        try:
            lat, lng = float(request.data.get('latitude')), float(request.data.get('longitude'))
            acc = float(request.data.get('accuracy') or 0)
        except (TypeError, ValueError):
            return Response({'error': 'Location is missing. Turn on GPS and try again.'}, status=400)
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return Response({'error': 'This location is not valid.'}, status=400)
        if acc > 50:
            return Response({'error': 'Your GPS is not exact yet (more than 50 m). Wait a few seconds outside and try again.'}, status=400)
        order = Order.objects.select_related('vendor').filter(pk=order_id, delivery_partner=request.user).first()
        if order is None:
            return Response({'error': 'Order not found or not assigned to you'}, status=404)
        late = order.status == 'delivered' and order.delivered_at and timezone.now() - order.delivered_at > AFTER_DELIVERY
        if order.dp_status not in ALLOWED or late:
            return Response({'error': 'You can save the location only at the customer, until 2 hours after delivery.'}, status=400)
        text = (order.delivery_address or '').strip()
        with transaction.atomic():
            rows = list(Address.objects.select_for_update().filter(user_id=order.buyer_id, full_address=text))
            if not rows:
                rows = [Address(user_id=order.buyer_id, label='Other', full_address=text or 'Saved by delivery partner',
                                town=order.vendor.town or '')]
            for a in rows:
                a.latitude, a.longitude, a.location_source, a.location_saved_at = lat, lng, 'rider', timezone.now()
                a.save()
        return Response({'ok': True, 'message': "Saved. The next order from this customer's address comes to this point."})
