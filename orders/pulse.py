"""A very small check for the seller web page (univerin.in/seller): how many new orders wait, and when
any order of the shop last changed. The page asks every few seconds and loads the full list only
when this answer changes, so new orders show almost at once without loading every order each time."""
from django.db.models import Count, Max, Q
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order


class VendorPulseView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            vendor = request.user.vendor
        except Exception:
            return Response({'error': 'You do not have a shop'}, status=400)
        row = Order.objects.filter(vendor=vendor).aggregate(
            count=Count('id'), placed=Count('id', filter=Q(status='placed')), changed=Max('updated_at'))
        return Response({'count': row['count'], 'placed': row['placed'],
                         'changed': row['changed'].isoformat() if row['changed'] else None})
