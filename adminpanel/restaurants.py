"""Phase C: restaurant management.

List, search and inspect restaurants in the admin's towns, and approve,
reject, suspend (hide from buyers) or reinstate them. Every change needs a
reason and is written to the audit log.

Buyers only see a restaurant when status='approved' and is_visible=True
(vendors/views.py), so "suspend" sets is_visible=False and leaves the seller's
own account and past orders alone.
"""
from datetime import timedelta

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, DecimalField, IntegerField, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.response import Response

from orders.models import Order
from vendors.models import Vendor

from .login_numbers import login_number_info
from .auth import AdminPermission, audit
from .models import ApprovalRequest, AuditLog, Town
from .dashboard import FAILED_STATUSES, allowed_towns, money, town_q
from .views import AdminView

MONEY = DecimalField(max_digits=14, decimal_places=2)
PAGE_SIZE = 25
ACTIONS = {
    # action: (statuses it can start from, fields it sets)
    'approve': ({'pending', 'rejected'}, {'status': 'approved'}),
    'reject': ({'pending', 'approved'}, {'status': 'rejected'}),
    'suspend': (None, {'is_visible': False, 'is_open': False}),
    'reinstate': (None, {'is_visible': True}),
    # Founder, 1 Jan 2027: switch a live restaurant to Open for the owner (e.g. they forgot).
    'open_shop': ({'approved'}, {'is_open': True}),
}


def free_delivery_above(v):
    """The limit customers really get: ₹350 (or a commercial rule) once the new billing is on for all."""
    from decimal import Decimal
    from billing.commercial import FreeDelivery
    value = FreeDelivery().above(v, v.min_order)
    return Decimal(str(value)) if value is not None else None   # the new billing gives a float (29 Dec 2026 fix)


def mask(value, keep=4):
    value = (value or '').strip()
    if not value:
        return ''
    return '•' * max(len(value) - keep, 0) + value[-keep:]


def image_url(field):
    try:
        return field.url if field else None
    except Exception:  # missing file or storage not configured
        return None


def state(v):
    if v.status != 'approved':
        return v.status                       # pending / rejected
    if not v.is_visible:
        return 'suspended'
    return 'open' if v.is_open else 'closed'


def visible_vendors(admin):
    qs = Vendor.objects.select_related('user')
    towns = allowed_towns(admin)
    return qs if towns is None else qs.filter(town_q('town', towns))


def row(v):
    return {
        'id': str(v.id), 'shop_name': v.shop_name, 'category': v.get_category_display(), 'town': v.town,
        'state': state(v), 'owner': v.user.full_name, 'phone_number': v.phone_number,
        'rating': round(v.rating or 0, 1), 'total_reviews': v.total_reviews,
        'fssai': bool(v.fssai_number), 'fssai_certificate': bool(v.fssai_certificate), 'created_at': v.created_at.isoformat(),
    }


class RestaurantsView(AdminView):
    permission_classes = [AdminPermission.require('restaurants.view')]

    def get(self, request):
        qs = visible_vendors(request.user)
        p = request.query_params
        town = (p.get('town') or '').strip()
        if town:
            if not request.user.sees_town(town):
                return Response({'error': 'You do not have access to this town.'}, status=403)
            qs = qs.filter(town__iexact=town)
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(shop_name__icontains=q) | Q(phone_number__icontains=q) | Q(user__full_name__icontains=q))
        st = p.get('state')
        if st == 'pending':
            qs = qs.filter(status='pending')
        elif st == 'rejected':
            qs = qs.filter(status='rejected')
        elif st == 'suspended':
            qs = qs.filter(status='approved', is_visible=False)
        elif st == 'live':
            qs = qs.filter(status='approved', is_visible=True)
        counts = visible_vendors(request.user).aggregate(
            all=Count('id'), pending=Count('id', filter=Q(status='pending')),
            live=Count('id', filter=Q(status='approved', is_visible=True)),
            suspended=Count('id', filter=Q(status='approved', is_visible=False)),
            rejected=Count('id', filter=Q(status='rejected')))
        # Waiting-for-approval first, then newest.
        # Restaurants waiting for approval first, then by name.
        qs = qs.order_by(Case(When(status='pending', then=0), default=1, output_field=IntegerField()), 'shop_name')
        page = Paginator(qs, PAGE_SIZE).get_page(p.get('page') or 1)
        return Response({'restaurants': [row(v) for v in page], 'counts': counts,
                         'page': page.number, 'pages': page.paginator.num_pages, 'total': page.paginator.count})


class RestaurantDetailView(AdminView):
    permission_classes = [AdminPermission.require('restaurants.view')]

    def get(self, request, vendor_id):
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        since = timezone.now() - timedelta(days=30)
        orders = Order.objects.filter(vendor=v).filter(Q(payment_mode='cod') | Q(payment_status='paid'))
        agg = orders.filter(created_at__gte=since).aggregate(
            orders=Count('id'), failed=Count('id', filter=Q(status__in=FAILED_STATUSES)),
            rejected=Count('id', filter=Q(status='rejected')),
            sales=Coalesce(Sum('total_amount', filter=~Q(status__in=FAILED_STATUSES)), Value(0), output_field=MONEY))
        recent = orders.order_by('-created_at')[:10]
        history = list(
            AuditLog.objects.filter(entity='restaurant', entity_id=str(v.id)).order_by('-id')[:20]
            .values('created_at', 'actor_email', 'action', 'reason'))
        me = request.user
        # A Catalog Manager sees only shop details and the menu (founder, 24 Dec 2026).
        business = me.can('orders.view')
        papers = me.can('restaurants.manage') or me.can('compliance.manage') or me.can('finance.view')
        full = me.role.key == 'super_admin'      # full bank and PAN (founder, 1 Jan 2027)
        data = row(v)
        data.update({
            'description': v.description or '', 'address': v.address, 'state_name': v.state,
            'login_number': login_number_info(v, request.user) if me.can('restaurants.manage') else None,
            'owner_phone': v.user.phone_number, 'owner_email': v.user.email or '',
            'opening_time': v.opening_time, 'closing_time': v.closing_time, 'weekly_off': v.weekly_off,
            'delivery_type': v.get_delivery_type_display(), 'delivery_radius_km': v.delivery_radius,
            'estimated_delivery_time': v.estimated_delivery_time, 'min_order': money(free_delivery_above(v)),
            'banner': image_url(v.banner_image),
            'location': {'lat': v.latitude, 'lng': v.longitude} if v.latitude and v.longitude else None,
            'compliance': None if not papers else {
                'fssai_number': v.fssai_number or '', 'fssai_certificate': image_url(v.fssai_certificate),
                'gstin': v.gstin or '', 'pan': v.pan if full else mask(v.pan, 4),
                'bank_name': v.bank_name or '', 'bank_account_name': v.bank_account_name or '',
                'bank_account': (v.bank_account_number or '') if full else mask(v.bank_account_number, 4),
                'ifsc': v.bank_ifsc_code or '', 'full': full,
            },
            'can_edit': full,      # founder, 1 Jan 2027: Super Admin has full control of the restaurant
            'last_30_days': None if not business else {
                'orders': agg['orders'], 'sales': money(agg['sales']), 'rejected_by_restaurant': agg['rejected'],
                'cancel_rate': round(agg['failed'] / agg['orders'] * 100, 1) if agg['orders'] else 0.0,
            },
            'recent_orders': None if not business else [{'order_number': o.order_number, 'status': o.status, 'total': money(o.total_amount),
                               'created_at': o.created_at.isoformat()} for o in recent],
            'history': [{'at': h['created_at'].isoformat(), 'by': h['actor_email'], 'action': h['action'],
                         'reason': h['reason']} for h in history],
            'can_manage': request.user.can('restaurants.manage'), 'can_menu': request.user.can('catalog.manage'),
            'billing_model': __import__('adminpanel.model_requests', fromlist=['model_info']).model_info(v, request.user) if business else None,
            'is_senior': is_senior(request.user),
            'town_choices': [t.name for t in Town.objects.order_by('name') if request.user.sees_town(t.name)]
                            if request.user.can('restaurants.manage') else [],
            'pending_request': (lambda q: q and {'id': q.id, 'by': q.requested_by.full_name, 'reason': q.reason,
                                                  'at': q.requested_at.isoformat()})(
                ApprovalRequest.objects.select_related('requested_by')
                .filter(kind='restaurant_suspend', entity_id=str(v.id), status='pending').first()),
        })
        return Response(data)


class RestaurantActionView(AdminView):
    permission_classes = [AdminPermission.require('restaurants.manage')]

    def post(self, request, vendor_id, action):
        if action not in ACTIONS:
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        allowed_from, change = ACTIONS[action]
        with transaction.atomic():
            v = visible_vendors(request.user).select_for_update(of=('self',)).filter(id=vendor_id).first()
            if not v:
                return Response({'error': 'Not found'}, status=404)
            if allowed_from and v.status not in allowed_from:
                return Response({'error': f'This restaurant is already {state(v)}.'}, status=400)
            if action == 'suspend' and (v.status != 'approved' or not v.is_visible):
                return Response({'error': 'Only a live restaurant can be suspended.'}, status=400)
            if action == 'open_shop' and (not v.is_visible or v.is_open):
                return Response({'error': 'Only a live restaurant that is switched off can be opened.'}, status=400)
            if action == 'reinstate' and v.is_visible:
                return Response({'error': 'This restaurant is not suspended.'}, status=400)
            # Founder, 11 Dec 2026: a Town Admin's suspension needs a senior admin's approval.
            if action == 'suspend' and not is_senior(request.user):
                if ApprovalRequest.objects.filter(kind='restaurant_suspend', entity_id=str(v.id), status='pending').exists():
                    return Response({'error': 'A suspension request for this restaurant is already waiting.'}, status=400)
                req = ApprovalRequest.objects.create(
                    kind='restaurant_suspend', entity_id=str(v.id), town=v.town, reason=reason,
                    title=f'Suspend {v.shop_name} ({v.town})', requested_by=request.user)
                audit(request, 'restaurant_suspend_requested', entity='restaurant', entity_id=v.id, reason=reason,
                      after={'shop': v.shop_name, 'request': req.id})
                return Response({'ok': True, 'requested': True, 'state': state(v)})
            apply_action(request, v, action, reason)
        return Response({'ok': True, 'state': state(v)})


def is_senior(me):
    return me.is_super_admin or me.role.key == 'regional_admin'


def apply_action(request, v, action, reason):
    """Change the restaurant and write the audit entry (caller holds the row lock)."""
    change = ACTIONS[action][1]
    before = {'state': state(v), **{k: getattr(v, k) for k in change}}
    for k, val in change.items():
        setattr(v, k, val)
    v.save(update_fields=[*change.keys(), 'updated_at'])
    audit(request, f'restaurant_{action}', entity='restaurant', entity_id=v.id,
          before=before, after={'state': state(v), 'shop': v.shop_name, 'town': v.town, **change},
          reason=reason)


class RestaurantCertificateView(AdminView):
    """Upload a restaurant's FSSAI certificate photo for them (e.g. sent on WhatsApp)."""
    permission_classes = [AdminPermission.require('restaurants.manage')]

    def post(self, request, vendor_id):
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        f = request.FILES.get('file')
        if not f:
            return Response({'error': 'Choose a photo of the certificate.'}, status=400)
        if not (f.content_type or '').startswith('image/'):
            return Response({'error': 'Please upload a photo (JPG or PNG).'}, status=400)
        if f.size > 8 * 1024 * 1024:
            return Response({'error': 'The photo is too large. Please use one under 8 MB.'}, status=400)
        had = bool(v.fssai_certificate)
        v.fssai_certificate = f
        v.save(update_fields=['fssai_certificate', 'updated_at'])
        audit(request, 'restaurant_fssai_uploaded', entity='restaurant', entity_id=v.id,
              before={'had_certificate': had}, after={'shop': v.shop_name, 'town': v.town},
              reason=(request.data.get('reason') or 'Uploaded by admin').strip()[:300])
        return Response({'ok': True, 'fssai_certificate': image_url(v.fssai_certificate)})


class RestaurantTownView(AdminView):
    """Correct a restaurant's town to one set up on Towns & regions."""
    permission_classes = [AdminPermission.require('restaurants.manage')]

    def post(self, request, vendor_id):
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        town = Town.objects.filter(name__iexact=(request.data.get('town') or '').strip()).first()
        if not town:
            return Response({'error': 'Choose one of the towns set up on Towns & regions.'}, status=400)
        if not request.user.sees_town(town.name):
            return Response({'error': 'This town is outside your area.'}, status=403)
        before = v.town
        v.town = town.name
        v.save(update_fields=['town', 'updated_at'])
        audit(request, 'restaurant_town_set', entity='restaurant', entity_id=v.id,
              before={'town': before}, after={'town': town.name, 'shop': v.shop_name})
        return Response({'ok': True, 'town': town.name})
