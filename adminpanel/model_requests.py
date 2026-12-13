"""Restaurant billing model requests (Model A / Model B), approved by admins in scope."""
from django.utils import timezone
from rest_framework.response import Response

from billing.choice import decide, effective_model
from billing.models import PricingModelRequest

from .auth import AdminPermission, audit
from .views import AdminView


def req_json(r):
    v = r.vendor
    return {'id': r.id, 'vendor_id': str(v.id), 'shop': v.shop_name, 'town': v.town or '',
            'from_model': r.from_model, 'to_model': r.to_model, 'status': r.status,
            'requested_by': r.requested_by.full_name, 'requested_at': r.requested_at.isoformat(),
            'decided_by': r.decided_by, 'decided_at': r.decided_at and r.decided_at.isoformat(),
            'reason': r.reason, 'starts_at': r.starts_at and timezone.localtime(r.starts_at).strftime('%d %b %Y'),
            'terms': r.terms}


def model_info(v, me):
    """Billing model block for the restaurant page."""
    pending = PricingModelRequest.objects.filter(vendor=v, status='pending').select_related('vendor', 'requested_by').first()
    history = PricingModelRequest.objects.filter(vendor=v).exclude(status='pending').select_related('vendor', 'requested_by')[:10]
    return {'current': effective_model(v), 'next': v.pricing_model_next or None,
            'next_from': v.pricing_model_from and timezone.localtime(v.pricing_model_from).strftime('%d %b %Y'),
            'pending': pending and req_json(pending), 'history': [req_json(h) for h in history],
            'can_decide': me.can('commercial.manage') and me.sees_town(v.town or '')}


class ModelRequestsView(AdminView):
    permission_classes = [AdminPermission.require('restaurants.view')]

    def get(self, request):
        qs = PricingModelRequest.objects.select_related('vendor', 'requested_by')
        status = request.query_params.get('status') or 'pending'
        if status != 'all':
            qs = qs.filter(status=status)
        rows = [req_json(r) for r in qs[:200] if request.user.sees_town(r.vendor.town or '')]
        return Response({'requests': rows})


class ModelRequestActionView(AdminView):
    permission_classes = [AdminPermission.require('commercial.manage')]

    def post(self, request, request_id, action):
        me = request.user
        r = PricingModelRequest.objects.select_related('vendor', 'requested_by').filter(id=request_id).first()
        if not r or not me.sees_town(r.vendor.town or ''):
            return Response({'error': 'Not found'}, status=404)
        if action not in ('approve', 'reject'):
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if action == 'reject' and len(reason) < 5:
            return Response({'error': 'Please write why it is not approved (the restaurant sees this).'}, status=400)
        try:
            decide(r, action == 'approve', me.full_name or me.email, reason)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        audit(request, f'pricing_model_{action}', entity='restaurant', entity_id=r.vendor_id,
              before={'model': r.from_model}, after={'model': r.to_model, 'starts': r.starts_at and r.starts_at.isoformat()},
              reason=reason)
        return Response({'ok': True, 'request': req_json(r)})
