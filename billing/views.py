"""Billing phase 1: checkout quote for the app's bill screen."""
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .config import billing_v2_enabled
from .engine import NotServiceable


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def checkout_quote(request):
    """POST {vendor_id, items, delivery_latitude, delivery_longitude}.

    Returns {"enabled": false} while the new billing is switched off, so the app
    keeps its current bill. When on, returns the server's full breakdown; the
    app shows these numbers and never calculates money itself.
    """
    if not billing_v2_enabled(request.user):
        return Response({'enabled': False})

    from vendors.models import Vendor
    from .checkout import checkout_v2

    data = request.data
    try:
        vendor = Vendor.objects.get(id=data.get('vendor_id'), status='approved')
    except (Vendor.DoesNotExist, ValueError, TypeError):
        return Response({'error': 'Shop not found or not approved'}, status=404)

    try:
        result = checkout_v2(vendor, data.get('items'),
                             data.get('delivery_latitude'), data.get('delivery_longitude'))
    except NotServiceable as exc:
        return Response({'enabled': True, 'serviceable': False, 'error': str(exc)}, status=400)
    except (ValueError, TypeError, ArithmeticError) as exc:
        return Response({'error': str(exc)}, status=400)

    return Response({
        'enabled': True,
        'serviceable': True,
        'breakdown': result['billing'],
        'amount_paise': result['amount_paise'],
    })
