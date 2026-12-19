"""Regions and towns (founder's document, section 6).

Towns are matched to restaurants, partners and buyers by name (Vendor.town,
User.town), so adding a town here never changes app data. Super Admin edits;
other admins see the towns they cover, with 30-day performance.
"""
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from statistics import median

from django.db import transaction
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, Lower, Trim
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from delivery_partner.models import DeliveryPartner
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .auth import AdminPermission, audit
from .dashboard import FAILED_STATUSES, money
from .models import Region, Town
from .towns import _key, areas, is_known, km_between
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
            'launched_on': t.launched_on and t.launched_on.isoformat(), 'latitude': t.latitude, 'longitude': t.longitude,
            'radius_km': t.radius_km and float(t.radius_km), 'villages': t.villages, **perf.get(t.name.lower(), {})}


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


def read_place(text):
    """'14.19, 79.16' as copied from Google Maps, or None."""
    parts = re.findall(r'-?\d+(?:\.\d+)?', str(text or ''))
    if len(parts) != 2:
        return None
    lat, lng = float(parts[0]), float(parts[1])
    return (lat, lng) if 6 <= lat <= 37 and 68 <= lng <= 98 else None        # inside India


class TownAreaView(AdminView):
    """The centre and radius of a town, and its village names. With preview it only says what would change."""

    def get(self, request, town_id):
        if (denied := super_only(request)):
            return denied
        t = Town.objects.filter(id=town_id).first()
        if not t:
            return Response({'error': 'Not found'}, status=404)
        # A first suggestion: the middle of this town's restaurants.
        spots = list(Vendor.objects.filter(town__iexact=t.name, status='approved', latitude__isnull=False, longitude__isnull=False)
                     .values_list('latitude', 'longitude'))
        middle = [round(median(x), 5) for x in zip(*spots)] if spots else None
        return Response({'suggested': middle and f'{middle[0]}, {middle[1]}', 'restaurants': len(spots)})

    def post(self, request, town_id):
        if (denied := super_only(request)):
            return denied
        d = request.data
        place = read_place(d.get('centre'))
        if not place:
            return Response({'error': 'Centre: paste two numbers from Google Maps, like 14.1954, 79.1585.'}, status=400)
        try:
            km = Decimal(str(d.get('radius_km'))).quantize(Decimal('0.1'))
        except InvalidOperation:
            km = Decimal('0')
        if not km.is_finite() or not 1 <= km <= 50:
            return Response({'error': 'The radius must be 1 to 50 km.'}, status=400)
        raw = d.get('villages') if isinstance(d.get('villages'), list) else []
        villages = list(dict.fromkeys(' '.join(str(v).split())[:80] for v in raw if len(_key(str(v))) >= 3))[:200]
        with transaction.atomic():
            t = Town.objects.select_for_update().filter(id=town_id).first()
            if not t:
                return Response({'error': 'Not found'}, status=404)
            for other in Town.objects.exclude(id=t.id):
                taken = {_key(other.name), *(_key(v) for v in other.villages)}
                clash = next((v for v in villages if _key(v) in taken), None)
                if clash:
                    return Response({'error': f'{clash} already belongs to {other.name}.'}, status=400)
            others = [o for o in areas() if o.id != t.id]
            mine = lambda lat, lng: (km_between(lat, lng, *place) <= float(km)
                                     and not any(km_between(lat, lng, o.latitude, o.longitude) < km_between(lat, lng, *place)
                                                 and km_between(lat, lng, o.latitude, o.longitude) <= float(o.radius_km) for o in others))
            keys = {_key(v) for v in villages}
            known = {n.strip().lower() for n in Town.objects.values_list('name', flat=True)}
            moving = [v for v in Vendor.objects.only('id', 'shop_name', 'town', 'latitude', 'longitude').order_by('shop_name')
                      if (v.town or '').strip().lower() not in known
                      and (_key(v.town) in keys or (v.latitude is not None and v.longitude is not None and mine(v.latitude, v.longitude)))]
            out = {'restaurants': [{'name': v.shop_name, 'town': v.town} for v in moving],
                   'meets': [o.name for o in others if km_between(o.latitude, o.longitude, *place) < float(km) + float(o.radius_km)]}
            if d.get('preview'):
                return Response(out)
            before = {'centre': [t.latitude, t.longitude], 'radius_km': str(t.radius_km or ''), 'villages': t.villages}
            (t.latitude, t.longitude), t.radius_km, t.villages = place, km, villages
            t.save()
            Vendor.objects.filter(id__in=[v.id for v in moving]).update(town=t.name)
            people = 0
            if keys:
                names = {u for u in User.objects.exclude(town=None).exclude(town='').values_list('town', flat=True).distinct()
                         if _key(u) in keys and not is_known(u)}
                people = User.objects.filter(town__in=names).update(town=t.name)
            audit(request, 'town_area_set', entity='town', entity_id=t.id, before=before,
                  after={'name': t.name, 'centre': list(place), 'radius_km': str(km), 'villages': villages,
                         'restaurants_moved': [f'{v.shop_name} (was {v.town})' for v in moving], 'people_moved': people})
        return Response({'ok': True, **out})


class PublicTownsView(APIView):
    """Towns UNIVERIN works in, for the apps (e.g. a delivery partner picks theirs).
    Public: only names of live and launching towns."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        names = (Town.objects.filter(status__in=(Town.STATUS_LIVE, Town.STATUS_LAUNCHING))
                 .order_by('name').values_list('name', flat=True))
        # The apps find the town of a place with these, so a village shows as its town.
        return Response({'towns': list(names), 'areas': [
            {'name': t.name, 'lat': t.latitude, 'lng': t.longitude, 'km': float(t.radius_km)}
            for t in areas() if t.status in (Town.STATUS_LIVE, Town.STATUS_LAUNCHING)]})
