"""Phase E: delivery partners.

List and inspect partners (with KYC documents), approve or reject KYC, and
help a stuck order: assign an online partner by hand, or take an order back
from a partner before pickup so the normal offer system finds someone else.
Every change needs a reason and is written to the audit log.
"""
from datetime import timedelta

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, When
from django.utils import timezone
from rest_framework.response import Response

from delivery_partner.models import DeliveryPartner
from orders.models import DeliveryOffer, Notification, Order
from vendors.image_url import https_image_url

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money, town_q
from .orders_admin import scoped_orders
from .restaurants import mask
from .views import AdminView

PAGE_SIZE = 30
ACTIVE_DP = ('accepted', 'arrived_at_shop', 'picked_up', 'arrived_at_buyer')
STALE_LOCATION = timedelta(minutes=10)


def scoped_partners(admin):
    qs = DeliveryPartner.objects.select_related('user')
    towns = allowed_towns(admin)
    return qs if towns is None else qs.filter(town_q('user__town', towns))


def state(dp):
    if dp.status != 'approved':
        return dp.status  # pending_kyc / pending_verification / rejected
    return 'online' if dp.is_online else 'offline'


def active_order(dp):
    return (Order.objects.filter(delivery_partner_id=dp.user_id, dp_status__in=ACTIVE_DP)
            .exclude(status__in=('cancelled', 'rejected', 'delivered')).select_related('vendor').first())


def doc(value):
    try:
        return https_image_url(value)
    except Exception:
        return None


def row(dp):
    loc_age = None
    if dp.location_updated_at:
        loc_age = int((timezone.now() - dp.location_updated_at).total_seconds() // 60)
    return {
        'id': str(dp.id), 'name': dp.user.full_name, 'phone': dp.user.phone_number or '', 'town': dp.user.town or '',
        'state': state(dp), 'vehicle': dp.get_vehicle_type_display() if dp.vehicle_type else '',
        'vehicle_number': dp.vehicle_number or '', 'location_minutes_ago': loc_age,
        'created_at': dp.created_at.isoformat(),
    }


class PartnersView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        p = request.query_params
        base = scoped_partners(request.user)
        qs = base
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(user__full_name__icontains=q) | Q(user__phone_number__icontains=q) |
                           Q(vehicle_number__icontains=q))
        st = p.get('state')
        if st == 'waiting':
            qs = qs.filter(status__in=('pending_kyc', 'pending_verification'))
        elif st == 'online':
            qs = qs.filter(status='approved', is_online=True)
        elif st == 'approved':
            qs = qs.filter(status='approved')
        elif st == 'rejected':
            qs = qs.filter(status='rejected')
        counts = base.aggregate(
            all=Count('id'), waiting=Count('id', filter=Q(status__in=('pending_kyc', 'pending_verification'))),
            online=Count('id', filter=Q(status='approved', is_online=True)),
            approved=Count('id', filter=Q(status='approved')), rejected=Count('id', filter=Q(status='rejected')))
        qs = qs.order_by(Case(When(status='pending_verification', then=0), When(is_online=True, then=1),
                              default=2, output_field=IntegerField()), 'user__full_name')
        page = Paginator(qs, PAGE_SIZE).get_page(p.get('page') or 1)
        busy = set(Order.objects.filter(delivery_partner_id__in=[d.user_id for d in page], dp_status__in=ACTIVE_DP)
                   .exclude(status__in=('cancelled', 'rejected', 'delivered'))
                   .values_list('delivery_partner_id', flat=True))
        from delivery_partner.ratings import averages
        stars = averages([d.user_id for d in page])
        rows = []
        for d in page:
            r = row(d)
            r['busy'] = d.user_id in busy
            r['rating'], r['ratings'] = stars.get(d.user_id, (None, 0))
            rows.append(r)
        return Response({'partners': rows, 'counts': counts, 'page': page.number,
                         'pages': page.paginator.num_pages, 'total': page.paginator.count})


class PartnerDetailView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request, partner_id):
        dp = scoped_partners(request.user).filter(id=partner_id).first()
        if not dp:
            return Response({'error': 'Not found'}, status=404)
        since = timezone.now() - timedelta(days=30)
        delivered = Order.objects.filter(delivery_partner_id=dp.user_id, dp_status='delivered')
        recent = (Order.objects.filter(delivery_partner_id=dp.user_id).select_related('vendor')
                  .order_by('-created_at')[:10])
        offers = DeliveryOffer.objects.filter(delivery_partner_id=dp.user_id, offered_at__gte=since)
        offer_counts = offers.aggregate(total=Count('id'), accepted=Count('id', filter=Q(status='accepted')),
                                        rejected=Count('id', filter=Q(status='rejected')),
                                        expired=Count('id', filter=Q(status='expired')))
        current = active_order(dp)
        data = row(dp)
        data.update({
            'rejection_reason': dp.rejection_reason or '',
            'missing': dp.missing_for_approval(),        # shown before approving (31 Dec 2026)
            'documents': {
                'aadhaar_number': mask(dp.aadhaar_number, 4), 'aadhaar': doc(dp.aadhaar_document),
                'pan_number': mask(dp.pan_number, 4), 'pan': doc(dp.pan_document),
                'licence_number': dp.driving_licence_number or '', 'licence': doc(dp.driving_licence_document),
                'selfie': doc(dp.selfie_photo),
            },
            'last_30_days': {
                'delivered': delivered.filter(updated_at__gte=since).count(),
                'offers': offer_counts['total'], 'accepted': offer_counts['accepted'],
                'rejected': offer_counts['rejected'], 'missed': offer_counts['expired'],
            },
            'all_time_delivered': delivered.count(),
            'current_order': current and {'id': str(current.id), 'order_number': current.order_number,
                                          'shop': current.vendor.shop_name, 'dp_status': current.dp_status},
            'recent_orders': [{'id': str(o.id), 'order_number': o.order_number, 'shop': o.vendor.shop_name,
                               'status': o.status, 'dp_status': o.dp_status, 'total': money(o.total_amount),
                               'created_at': o.created_at.isoformat()} for o in recent],
            'can_manage': request.user.can('partners.manage'),
            'rating': __import__('delivery_partner.ratings', fromlist=['summary']).summary(dp.user_id),
            'payout': __import__('delivery_partner.payout', fromlist=['payout_json']).payout_json(dp),
            'town_choices': [t.name for t in __import__('adminpanel.models', fromlist=['Town']).Town.objects.order_by('name')
                             if request.user.sees_town(t.name)] if request.user.can('partners.manage') else [],
        })
        return Response(data)


class PartnerActionView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request, partner_id, action):
        if action not in ('approve', 'reject', 'set-offline', 'hold', 'release'):
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        with transaction.atomic():
            dp = scoped_partners(request.user).select_for_update(of=('self',)).filter(id=partner_id).first()
            if not dp:
                return Response({'error': 'Not found'}, status=404)
            before = {'state': state(dp)}
            if action == 'hold':
                # Founder, 31 Dec 2026: stop an approved partner for a while; no orders, cannot go online.
                if dp.status != 'approved':
                    return Response({'error': 'Only an approved partner can be put on hold.'}, status=400)
                if active_order(dp):
                    return Response({'error': 'This partner is on a delivery. Take the order back first.'}, status=400)
                dp.status, dp.rejection_reason, dp.is_online = 'on_hold', reason, False
                fields = ['status', 'rejection_reason', 'is_online']
            elif action == 'release':
                if dp.status != 'on_hold':
                    return Response({'error': 'This partner is not on hold.'}, status=400)
                dp.status, dp.rejection_reason = 'approved', ''
                fields = ['status', 'rejection_reason']
            elif action == 'approve':
                if dp.status == 'approved':
                    return Response({'error': 'Already approved.'}, status=400)
                if dp.status == 'on_hold':
                    return Response({'error': 'This partner is on hold. Use "Lift hold".'}, status=400)
                missing = dp.missing_for_approval()
                if missing:
                    return Response({'error': 'Cannot approve yet. Missing: ' + ', '.join(missing) + '.', 'missing': missing}, status=400)
                dp.status, dp.rejection_reason = 'approved', ''
                fields = ['status', 'rejection_reason']
            elif action == 'reject':
                if dp.status == 'rejected':
                    return Response({'error': 'Already rejected.'}, status=400)
                if active_order(dp):
                    return Response({'error': 'This partner is on a delivery. Take the order back first.'}, status=400)
                dp.status, dp.rejection_reason, dp.is_online = 'rejected', reason, False
                fields = ['status', 'rejection_reason', 'is_online']
            else:
                if not dp.is_online:
                    return Response({'error': 'This partner is already offline.'}, status=400)
                dp.is_online = False
                fields = ['is_online']
            dp._offline_reason = 'admin'
            dp.save(update_fields=[*fields, 'updated_at'])
            audit(request, f'partner_{action.replace("-", "_")}', entity='partner', entity_id=dp.id, reason=reason,
                  before=before, after={'state': state(dp), 'name': dp.user.full_name})
        return Response({'ok': True, 'state': state(dp)})


# ── stuck orders ────────────────────────────────────────────────────────────

class AssignablePartnersView(AdminView):
    """Online, approved, free partners for an order's town, nearest first when we know where they are."""
    permission_classes = [AdminPermission.require('orders.view')]

    def get(self, request, order_id):
        order = scoped_orders(request.user).filter(id=order_id).first()
        if not order:
            return Response({'error': 'Not found'}, status=404)
        busy = (Order.objects.filter(dp_status__in=ACTIVE_DP).exclude(status__in=('cancelled', 'rejected', 'delivered'))
                .values_list('delivery_partner_id', flat=True))
        qs = (DeliveryPartner.objects.select_related('user').filter(status='approved', is_online=True)
              .exclude(user_id__in=busy).filter(user__town__iexact=order.vendor.town))
        out = []
        for dp in qs[:50]:
            dist = None
            if dp.current_latitude and order.vendor.latitude:
                from vendors.serializers import calculate_distance
                try:
                    dist = round(calculate_distance(order.vendor.latitude, order.vendor.longitude,
                                                    dp.current_latitude, dp.current_longitude), 1)
                except Exception:
                    dist = None
            r = row(dp)
            r['distance_km'] = dist
            out.append(r)
        out.sort(key=lambda r: (r['distance_km'] is None, r['distance_km'] or 0))
        return Response({'partners': out})


def notify_partner(user, order, title, message):
    from orders.push_service import queue_push_notification
    n = Notification.objects.create(user=user, type='delivery_offer', title=title, message=message, order=order)
    queue_push_notification(user=user, title=title, message=message, notification=n)


class OrderPartnerActionView(AdminView):
    permission_classes = [AdminPermission.require('orders.manage')]

    def post(self, request, order_id, action):
        if action not in ('assign', 'take-back'):
            return Response({'error': 'Unknown action'}, status=400)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        if not scoped_orders(request.user).filter(id=order_id).exists():
            return Response({'error': 'Not found'}, status=404)

        with transaction.atomic():
            order = Order.objects.select_for_update().select_related('vendor').get(id=order_id)
            if action == 'assign':
                if order.status not in ('accepted', 'preparing'):
                    return Response({'error': 'Only accepted or preparing orders can be assigned.'}, status=400)
                if order.delivery_partner_id is not None:
                    return Response({'error': 'This order already has a delivery partner.'}, status=400)
                dp = (DeliveryPartner.objects.select_for_update().select_related('user')
                      .filter(id=request.data.get('partner_id')).first())
                if not dp or dp.status != 'approved' or not dp.is_online:
                    return Response({'error': 'Choose an approved partner who is online.'}, status=400)
                if not request.user.sees_town(dp.user.town or ''):
                    return Response({'error': 'This partner is outside your towns.'}, status=403)
                if active_order(dp):
                    return Response({'error': 'This partner is already on a delivery.'}, status=400)
                now = timezone.now()
                DeliveryOffer.objects.filter(order=order, status='pending').update(status='cancelled', responded_at=now)
                order.delivery_partner, order.dp_status = dp.user, 'accepted'
                order.save(update_fields=['delivery_partner', 'dp_status', 'updated_at'])
                notify_partner(dp.user, order, 'New delivery assigned',
                               f'Order #{order.order_number} from {order.vendor.shop_name} is assigned to you. Open UNIVERIN.')
                audit(request, 'order_partner_assigned', entity='order', entity_id=order.id, reason=reason,
                      after={'order': order.order_number, 'partner': dp.user.full_name})
                return Response({'ok': True})

            # take back
            if order.delivery_partner_id is None:
                return Response({'error': 'This order has no delivery partner.'}, status=400)
            if order.dp_status not in ('accepted', 'arrived_at_shop'):
                return Response({'error': 'The partner has already picked up this order. Call them instead.'}, status=400)
            if order.status not in ('accepted', 'preparing'):
                return Response({'error': 'This order is not active.'}, status=400)
            old = order.delivery_partner
            order.delivery_partner, order.dp_status = None, 'unassigned'
            order.save(update_fields=['delivery_partner', 'dp_status', 'updated_at'])
            DeliveryOffer.objects.filter(order=order, delivery_partner=old, status='accepted').update(status='cancelled')
            notify_partner(old, order, 'Delivery removed',
                           f'Order #{order.order_number} was moved to another partner by UNIVERIN support.')
            audit(request, 'order_partner_taken_back', entity='order', entity_id=order.id, reason=reason,
                  after={'order': order.order_number, 'partner': old.full_name})
            from orders.dispatch_service import create_next_delivery_offer
            transaction.on_commit(lambda oid=order.id: create_next_delivery_offer(oid))
        return Response({'ok': True})


class PartnerTownView(AdminView):
    """Set a delivery partner's town (founder, 11 Dec 2026: every partner has a town)."""
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request, partner_id):
        from .models import Town
        dp = scoped_partners(request.user).select_related('user').filter(id=partner_id).first()
        if not dp:
            return Response({'error': 'Not found'}, status=404)
        town = Town.objects.filter(name__iexact=(request.data.get('town') or '').strip()).first()
        if not town:
            return Response({'error': 'Choose one of the towns set up on Towns & regions.'}, status=400)
        if not request.user.sees_town(town.name):
            return Response({'error': 'This town is outside your area.'}, status=403)
        before = dp.user.town or ''
        dp.user.town = town.name
        dp.user.save(update_fields=['town'])
        audit(request, 'partner_town_set', entity='partner', entity_id=dp.id,
              before={'town': before}, after={'town': town.name, 'name': dp.user.full_name})
        return Response({'ok': True, 'town': town.name})
