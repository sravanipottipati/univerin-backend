"""Buyer's home screen: the delivery code, big (founder, 31 Dec 2026).

GET /api/orders/on-the-way/  →  {"orders": [{id, order_number, shop_name, rider_name, delivery_otp, dp_status}]}
Only the buyer's own orders that a delivery partner has picked up; the code is the same one shown on the order page.
"""
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order


class OnTheWayView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = (Order.objects.filter(buyer=request.user, dp_status__in=('picked_up', 'arrived_at_buyer'))
                .exclude(status__in=('delivered', 'cancelled', 'rejected')).exclude(delivery_otp__isnull=True)
                .exclude(delivery_otp='').select_related('vendor', 'delivery_partner').order_by('-created_at')[:3])
        return Response({'orders': [{
            'id': str(o.id), 'order_number': o.order_number, 'shop_name': o.vendor.shop_name,
            'rider_name': o.delivery_partner.full_name if o.delivery_partner_id else '',
            'delivery_otp': o.delivery_otp, 'dp_status': o.dp_status,
        } for o in rows]})
