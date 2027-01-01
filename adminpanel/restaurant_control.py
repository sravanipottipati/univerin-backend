"""Super Admin: full control of one restaurant (founder, 1 Jan 2027).

Edit the shop's profile, timings, delivery settings, documents and bank details, and accept or
reject its waiting orders for it. Super Admin only; every change needs a reason and is written to
the audit log (bank numbers masked there). A bank change also tells the owner at once.
"""
import re

from django.db import transaction
from django.utils import timezone
from rest_framework.response import Response

from orders.models import Order

from .auth import audit
from .views import AdminView
from .restaurants import mask, visible_vendors

TEXT = ('shop_name', 'phone_number', 'description', 'address', 'fssai_number', 'gstin', 'pan',
        'bank_name', 'bank_account_name', 'bank_account_number', 'bank_ifsc_code', 'weekly_off')
TIMES = ('opening_time', 'closing_time')
BANK = ('bank_name', 'bank_account_name', 'bank_account_number', 'bank_ifsc_code')
SECRET = ('bank_account_number', 'pan')
IFSC = re.compile(r'^[A-Z]{4}0[A-Z0-9]{6}$')
RUNNING = ('placed', 'accepted', 'preparing')


def super_only(request):
    if request.user.role.key != 'super_admin':
        return Response({'error': 'Only a Super Admin can do this.'}, status=403)
    return None


def editable(v):
    """Everything the form shows, unmasked (Super Admin only)."""
    return {**{f: getattr(v, f) or '' for f in TEXT + TIMES},
            'breaks': v.breaks or [], 'delivery_radius': v.delivery_radius,
            'estimated_delivery_time': v.estimated_delivery_time, 'pickup_code_required': v.pickup_code_required,
            'is_open': v.is_open, 'latitude': v.latitude, 'longitude': v.longitude,
            'category': v.category, 'extra_categories': list(v.extra_categories or [])}


def running_orders(v):
    rows = Order.objects.filter(vendor=v, status__in=RUNNING).order_by('created_at')[:30]
    return [{'id': str(o.id), 'order_number': o.order_number, 'status': o.status,
             'total': str(o.total_amount), 'created_at': o.created_at.isoformat()} for o in rows]


class RestaurantEditView(AdminView):
    def get(self, request, vendor_id):
        if (no := super_only(request)):
            return no
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        return Response({'fields': editable(v), 'running_orders': running_orders(v)})

    def post(self, request, vendor_id):
        if (no := super_only(request)):
            return no
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        data = request.data.get('fields') or {}
        from vendors.hours import clean_breaks, parse
        with transaction.atomic():
            v = visible_vendors(request.user).select_for_update(of=('self',)).filter(id=vendor_id).first()
            if not v:
                return Response({'error': 'Not found'}, status=404)
            before = editable(v)
            for f in TEXT:
                if f in data:
                    setattr(v, f, (str(data[f] or '').strip()) or None)
            if not (v.shop_name or '').strip():
                return Response({'error': 'Shop name is needed.'}, status=400)
            for f in TIMES:
                if f in data:
                    value = str(data[f] or '').strip()
                    if value and not parse(value):
                        return Response({'error': 'Use a time like 9:00 AM.'}, status=400)
                    setattr(v, f, value or None)
            if 'breaks' in data:
                breaks, err = clean_breaks(data['breaks'] or [], v.opening_time, v.closing_time)
                if err:
                    return Response({'error': err}, status=400)
                v.breaks = breaks
            if v.bank_ifsc_code:
                v.bank_ifsc_code = v.bank_ifsc_code.upper()
                if not IFSC.match(v.bank_ifsc_code):
                    return Response({'error': 'IFSC looks wrong (like CNRB0013220).'}, status=400)
            if v.bank_account_number and not re.fullmatch(r'\d{6,18}', v.bank_account_number):
                return Response({'error': 'Account number must be 6 to 18 digits.'}, status=400)
            try:
                if 'delivery_radius' in data:
                    km = float(data['delivery_radius'])
                    if not 0.5 <= km <= 20:
                        return Response({'error': 'Delivery radius must be 0.5 to 20 km.'}, status=400)
                    v.delivery_radius = km
                if 'estimated_delivery_time' in data:
                    mins = int(data['estimated_delivery_time'])
                    if not 1 <= mins <= 180:
                        return Response({'error': 'Delivery time must be 1 to 180 minutes.'}, status=400)
                    v.estimated_delivery_time = mins
                for f in ('latitude', 'longitude'):
                    if f in data and data[f] not in (None, ''):
                        setattr(v, f, float(data[f]))
            except (TypeError, ValueError):
                return Response({'error': 'Please check the numbers.'}, status=400)
            if 'category' in data or 'extra_categories' in data:
                kinds = {k for k, _ in v.CATEGORY_CHOICES[:4]}
                main = data.get('category', v.category)
                extra = [c for c in (data.get('extra_categories') or []) if c != main]
                if main not in kinds or any(c not in kinds for c in extra):
                    return Response({'error': 'Pick restaurant, bakery, cafe or juice shop.'}, status=400)
                v.category, v.extra_categories = main, sorted(set(extra))
            for f in ('pickup_code_required', 'is_open'):
                if f in data:
                    setattr(v, f, data[f] in (True, 'true', '1', 1))
            after = editable(v)
            changed = [f for f in after if after[f] != before[f]]
            if not changed:
                return Response({'ok': True, 'changed': []})
            bank_changed = any(f in changed for f in BANK)
            if bank_changed:
                v.bank_changed_at = timezone.now()
            v.save()
            show = lambda d: {f: (mask(d[f], 4) if f in SECRET else d[f]) for f in changed}
            audit(request, 'restaurant_edit', entity='restaurant', entity_id=v.id, reason=reason,
                  before=show(before), after={'shop': v.shop_name, **show(after)})
        if bank_changed:
            from orders.views import create_notification
            create_notification(user=v.user, notif_type='settlement', title='Bank details changed',
                                message='UNIVERIN updated your shop bank details. If this is wrong, contact UNIVERIN support at once.')
        return Response({'ok': True, 'changed': changed})


class RestaurantOrderActionView(AdminView):
    """Accept or reject a waiting order for the restaurant (same steps as the seller's own button)."""

    def post(self, request, vendor_id, order_id, action):
        if (no := super_only(request)):
            return no
        if action not in ('accepted', 'rejected'):
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        order = v and Order.objects.filter(id=order_id, vendor=v).first()
        if not order:
            return Response({'error': 'Not found'}, status=404)
        from rest_framework.test import APIRequestFactory, force_authenticate
        from orders.views import UpdateOrderStatusView
        body = {'status': action}
        if request.data.get('prep_minutes') not in (None, ''):
            body['prep_minutes'] = request.data.get('prep_minutes')
        inner = APIRequestFactory().post(f'/api/orders/{order.id}/status/', body, format='json')
        force_authenticate(inner, user=v.user)
        r = UpdateOrderStatusView.as_view()(inner, order_id=order.id)
        if r.status_code >= 400:
            return Response({'error': (r.data or {}).get('error', 'Could not change the order.')}, status=r.status_code)
        audit(request, f'restaurant_order_{action}', entity='order', entity_id=order.id, reason=reason,
              after={'shop': v.shop_name, 'order': order.order_number})
        return Response({'ok': True})
