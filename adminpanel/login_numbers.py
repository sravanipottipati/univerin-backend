"""Restaurant login number: approve a lost-SIM request, or start a change for a seller who cannot log in."""
from django.db import transaction
from rest_framework.response import Response

from users.models import LoginNumberChange
from users.phone_change import PhoneChangeError, apply, change_json, confirm, reject, start

from .auth import AdminPermission, audit
from .views import AdminView


def login_number_info(v, me):
    rows = LoginNumberChange.objects.filter(user=v.user)
    pending = rows.filter(status='pending').order_by('-id').first()
    return {'current': v.user.phone_number, 'pending': pending and change_json(pending),
            'history': [change_json(c) for c in rows.filter(status__in=('done', 'rejected')).order_by('-id')[:5]],
            'can_manage': me.can('restaurants.manage') and me.sees_town(v.town or '')}


class LoginNumberActionView(AdminView):
    """POST restaurants/<id>/login-number/<approve|reject|start|confirm>/"""
    permission_classes = [AdminPermission.require('restaurants.manage')]

    def post(self, request, vendor_id, action):
        from .restaurants import visible_vendors
        me, d = request.user, request.data
        v = visible_vendors(me).filter(id=vendor_id).select_related('user').first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        by = me.full_name or me.email
        reason = (d.get('reason') or '').strip()
        if action != 'confirm' and len(reason) < 5:
            return Response({'error': 'Write what you checked (for example: Aadhaar and FSSAI certificate).'}, status=400)
        try:
            if action == 'start':
                c = start(v.user, d.get('new_phone'), by_admin=by)
                LoginNumberChange.objects.filter(pk=c.pk).update(reason=reason[:300])
            elif action == 'confirm':
                c = confirm(v.user, d.get('otp'), admin=by)
                reason = c.reason
            elif action in ('approve', 'reject'):
                with transaction.atomic():
                    c = LoginNumberChange.objects.select_for_update().filter(user=v.user, status='pending').order_by('-id').first()
                    if c is None:
                        return Response({'error': 'This request was already decided.'}, status=409)
                    if action == 'approve':
                        c.reason = reason[:300]
                        apply(c, by)
                    else:
                        reject(c, by, reason)
            else:
                return Response({'error': 'Unknown action'}, status=400)
        except PhoneChangeError as e:
            return Response({'error': str(e)}, status=e.status)
        audit(request, f'login_number_{action}', entity='restaurant', entity_id=v.id,
              before={'phone': c.old_phone}, after={'phone': c.new_phone}, reason=reason)
        return Response({'ok': True})
