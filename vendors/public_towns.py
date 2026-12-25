"""Towns for the website (25 Dec 2026): the live home page and the town pages (univerin.in/town/<name>).

Public, no login. Only towns that are live or launching soon, with how many shops there are and how many are
open right now. Kept for 2 minutes so a busy home page does not load the database.
"""
from django.core.cache import cache
from django.utils.text import slugify
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


def town_rows():
    rows = cache.get('public_towns_v1')
    if rows is not None:
        return rows
    from adminpanel.models import Town
    from vendors.hours import status as shop_status
    from vendors.models import Vendor
    shops = list(Vendor.objects.filter(status='approved', is_visible=True).only('id', 'town', 'is_open', 'opening_time', 'closing_time', 'breaks', 'weekly_off'))
    rows = []
    for t in Town.objects.filter(status__in=['live', 'launching']).order_by('name'):
        mine = [s for s in shops if (s.town or '').strip().lower() == t.name.strip().lower()]
        rows.append({'name': t.name, 'slug': slugify(t.name), 'district': t.district, 'status': t.status,
                     'shops': len(mine), 'open_now': sum(1 for s in mine if shop_status(s)['open']),
                     'lat': t.latitude, 'lng': getattr(t, 'longitude', None)})
    cache.set('public_towns_v1', rows, 120)
    return rows


class PublicTownsView(APIView):
    """GET /api/vendors/towns/ -> {"towns": [...]}"""
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({'towns': town_rows()})
