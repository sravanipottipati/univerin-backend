"""Regions and towns (founder's document, section 6).

Towns are matched to restaurants, partners and buyers by name (Vendor.town,
User.town), so adding a town here never changes app data. Super Admin edits;
other admins see the towns they cover, with 30-day performance.
"""
from datetime import timedelta

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, Lower, Trim
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from delivery_partner.models import DeliveryPartner
from orders.models import Order
from vendors.models import Vendor

from .auth import AdminPermission, audit
from .dashboard import FAILED_STATUSES, money
from .models import Region, Town
from .views import AdminView

MONEY = DecimalField(max_digits=14, decimal_places=2)


def performance(names):
    """30-day numbers per lower-case town name."""
    since = timezone.now() - timedelta(days=30)
    out = {n: {'restaurants': 0, 'live_restaurants': 0, 'partners': 0, 'orders': 0, 'sales': '0.00'} for n in names}
    for r in (Vendor.objects.annotate(t=Lower(Trim('town'))).filter(t__in=names).values('t')
              .annotate(n=Count('id'), live=Count('id', filter=Q(status='approved', is_visible=True)))):
        out[r['t']].update(restaurants=r['n'], live_restaurants=r['live'])
    for r in (DeliveryPartner.objects.annotate(t=Lower(Trim('user__town'))).filter(t__in=names, status='approved')
              .values('t').annotate(n=Count('id'))):
        out[r['t']]['partners'] = r['n']
    for r in (Order.objects.filter(Q(payment_mode='cod') | Q(payment_status='paid'), created_at__gte=since)
              .annotate(t=Lower(Trim('vendor__town'))).filter(t__in=names).values('t')
              .annotate(n=Count('id'), sales=Coalesce(Sum('total_amount', filter=~Q(status__in=FAILED_STATUSES)),
                                                      Value(0), output_field=MONEY))):
        out[r['t']].update(orders=r['n'], sales=money(r['sales']))
    return out


def town_json(t, perf):
    return {'id': t.id, 'name': t.name, 'region_id': t.region_id, 'district': t.district, 'status': t.status,
            'launched_on': t.launched_on and t.launched_on.isoformat(), **perf.get(t.name.lower(), {})}


class GeographyView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        me = request.user
        names = me.town_names()
        towns = list(Town.objects.select_related('region'))
        if names is not None:
            towns = [t for t in towns if t.name.lower() in names]
        perf = performance([t.name.lower() for t in towns])
        known = {t.name.lower() for t in Town.objects.all()}
        # Towns restaurants use that are not set up here yet (Super Admin only).
        unlisted = []
        if me.is_super_admin:
            unlisted = sorted({v.strip().title() for v in Vendor.objects.values_list('town', flat=True)
                               if v and v.strip() and v.strip().lower() not in known})
        regions = Region.objects.all() if names is None else Region.objects.filter(towns__in=[t.id for t in towns]).distinct()
        return Response({
            'regions': [{'id': r.id, 'name': r.name, 'state': r.state} for r in regions],
            'towns': [town_json(t, perf) for t in towns],
            'unlisted_towns': unlisted,
            'can_edit': me.is_super_admin,
        })


def super_only(request):
    if not request.user.is_super_admin:
        return Response({'error': 'Only the Super Admin can change regions and towns.'}, status=403)
    return None


class RegionsView(AdminView):
    def post(self, request):
        if (denied := super_only(request)):
            return denied
        name = (request.data.get('name') or '').strip()
        if len(name) < 2:
            return Response({'error': 'Give the region a name.'}, status=400)
        if Region.objects.filter(name__iexact=name).exists():
            return Response({'error': 'A region with this name already exists.'}, status=400)
        r = Region.objects.create(name=name, state=(request.data.get('state') or 'Andhra Pradesh').strip()[:80])
        audit(request, 'region_created', entity='region', entity_id=r.id, after={'name': r.name})
        return Response({'id': r.id}, status=201)


class RegionDetailView(AdminView):
    def patch(self, request, region_id):
        if (denied := super_only(request)):
            return denied
        r = Region.objects.filter(id=region_id).first()
        if not r:
            return Response({'error': 'Not found'}, status=404)
        name = (request.data.get('name') or r.name).strip()
        if Region.objects.filter(name__iexact=name).exclude(id=r.id).exists():
            return Response({'error': 'A region with this name already exists.'}, status=400)
        before = {'name': r.name}
        r.name = name
        r.save(update_fields=['name'])
        audit(request, 'region_renamed', entity='region', entity_id=r.id, before=before, after={'name': r.name})
        return Response({'ok': True})


class TownsView(AdminView):
    def post(self, request):
        if (denied := super_only(request)):
            return denied
        d = request.data
        name = (d.get('name') or '').strip()
        if len(name) < 2:
            return Response({'error': 'Give the town a name.'}, status=400)
        if Town.objects.filter(name__iexact=name).exists():
            return Response({'error': 'This town is already set up.'}, status=400)
        region = Region.objects.filter(id=d.get('region_id')).first() if d.get('region_id') else None
        status = d.get('status') if d.get('status') in dict(Town.STATUSES) else Town.STATUS_LIVE
        t = Town.objects.create(name=name.title(), region=region, district=(d.get('district') or '').strip()[:80],
                                status=status)
        audit(request, 'town_created', entity='town', entity_id=t.id,
              after={'name': t.name, 'region': region and region.name, 'status': t.status})
        return Response({'id': t.id}, status=201)


class TownDetailView(AdminView):
    def patch(self, request, town_id):
        if (denied := super_only(request)):
            return denied
        t = Town.objects.select_related('region').filter(id=town_id).first()
        if not t:
            return Response({'error': 'Not found'}, status=404)
        d = request.data
        before = {'region': t.region and t.region.name, 'status': t.status, 'district': t.district}
        if 'region_id' in d:
            t.region = Region.objects.filter(id=d['region_id']).first() if d['region_id'] else None
        if 'status' in d:
            if d['status'] not in dict(Town.STATUSES):
                return Response({'error': 'Unknown status.'}, status=400)
            if d['status'] == Town.STATUS_LIVE and t.status != Town.STATUS_LIVE and not t.launched_on:
                t.launched_on = timezone.localdate()
            t.status = d['status']
        if 'district' in d:
            t.district = (d['district'] or '').strip()[:80]
        t.save()
        after = {'region': t.region and t.region.name, 'status': t.status, 'district': t.district}
        audit(request, 'town_updated', entity='town', entity_id=t.id, before=before, after={'name': t.name, **after},
              reason=(d.get('reason') or '').strip())
        return Response({'ok': True})


class PublicTownsView(APIView):
    """Towns UNIVERIN works in, for the apps (e.g. a delivery partner picks theirs).
    Public: only names of live and launching towns."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        names = (Town.objects.filter(status__in=(Town.STATUS_LIVE, Town.STATUS_LAUNCHING))
                 .order_by('name').values_list('name', flat=True))
        return Response({'towns': list(names)})
