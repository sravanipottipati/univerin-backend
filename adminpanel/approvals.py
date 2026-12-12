"""Approval requests (founder's document, section 16).

A Town Admin asks to suspend a restaurant; a senior admin (Super Admin or a
Regional Admin covering the town) approves or rejects it. The requester can
withdraw it. Nobody approves their own request.
"""
from django.db import transaction
from django.utils import timezone
from rest_framework.response import Response

from vendors.models import Vendor

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, town_q
from .models import ApprovalRequest
from .restaurants import apply_action, is_senior, state
from .views import AdminView


def visible(me):
    qs = ApprovalRequest.objects.select_related('requested_by', 'decided_by')
    towns = allowed_towns(me)
    return qs if towns is None else qs.filter(town_q('town', towns))


def row(r, me):
    return {'id': r.id, 'kind': r.kind, 'title': r.title, 'town': r.town, 'reason': r.reason, 'status': r.status,
            'entity_id': r.entity_id, 'requested_by': r.requested_by.full_name, 'requested_at': r.requested_at.isoformat(),
            'decided_by': r.decided_by and r.decided_by.full_name, 'decided_at': r.decided_at and r.decided_at.isoformat(),
            'decision_reason': r.decision_reason,
            'can_decide': r.status == 'pending' and is_senior(me) and r.requested_by_id != me.id,
            'can_withdraw': r.status == 'pending' and r.requested_by_id == me.id}


class ApprovalsView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        status = request.query_params.get('status', 'pending')
        rows = visible(request.user).filter(status=status)[:100] if status == 'pending' else visible(request.user).exclude(status='pending')[:100]
        return Response({'requests': [row(r, request.user) for r in rows]})


class ApprovalActionView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def post(self, request, request_id, action):
        me = request.user
        reason = (request.data.get('reason') or '').strip()
        if action not in ('approve', 'reject', 'withdraw'):
            return Response({'error': 'Unknown action'}, status=400)
        if action != 'withdraw' and len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        with transaction.atomic():
            r = visible(me).select_for_update(of=('self',)).filter(id=request_id).first()
            if not r:
                return Response({'error': 'Not found'}, status=404)
            info = row(r, me)
            if (action == 'withdraw' and not info['can_withdraw']) or (action != 'withdraw' and not info['can_decide']):
                return Response({'error': 'You cannot do this on this request.'}, status=403)
            if action == 'approve':
                v = Vendor.objects.select_for_update().filter(id=r.entity_id).first()
                if not v or v.status != 'approved' or not v.is_visible:
                    return Response({'error': f'The restaurant is no longer live ({state(v) if v else "deleted"}).'}, status=400)
                apply_action(request, v, 'suspend', f'Requested by {r.requested_by.full_name}: {r.reason}. Approved: {reason}')
            r.status = {'approve': 'approved', 'reject': 'rejected', 'withdraw': 'cancelled'}[action]
            r.decided_by, r.decided_at, r.decision_reason = me, timezone.now(), reason
            r.save()
            audit(request, f'approval_{action}', entity='approval_request', entity_id=r.id, reason=reason,
                  after={'title': r.title, 'status': r.status})
        return Response({'ok': True, 'request': row(r, me)})
