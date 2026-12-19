"""Smart assistant for delivery partners, packs 2 and 3 (sir, 18 Dec 2026, point 7).

GET  /dp/assistant/    today's target, level, busy hours and shops, the week, going home, SOS
POST /dp/going-home/   {"on": true} or {"latitude", "longitude"} to save the home place
POST /dp/sos/          {"on": true, "latitude", "longitude"} / {"on": false}

The target and the levels count deliveries only, never speed, so nobody rides fast for
them. No money is added here: a target bonus waits for the founder's decision.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db.models import Avg
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from billing.session_bonus import progress, recent

from .geo_utils import haversine_km
from .models import DeliveryPartner, OnlineSession, PartnerSOS

BUSY_DAYS = 28
BUSY_MIN_ORDERS = 30      # fewer orders than this say nothing about busy times
GOING_HOME = timedelta(hours=3)
SOS_OPEN = timedelta(hours=12)
HOME_KM = 1.0


def _num(v):
    return float(Decimal(v or 0))


# ── Busy time and place ───────────────────────────────────────────────────
def busy(town, now=None):
    """Levels only ('high', 'medium', 'low'): the real order counts stay with UNIVERIN."""
    town = (town or '').strip()
    if not town:
        return None
    now = timezone.localtime(now or timezone.now())
    key = f'dp-busy:{town.lower()}:{now:%Y%m%d%H}'.replace(' ', '_')
    saved = cache.get(key)
    if saved is not None:
        return saved or None
    from orders.models import Order
    rows = list(Order.objects.filter(vendor__town__iexact=town, status='delivered', created_at__gte=now - timedelta(days=BUSY_DAYS))
                .values_list('created_at', 'vendor_id', 'vendor__shop_name', 'vendor__latitude', 'vendor__longitude'))
    result = {}
    if len(rows) >= BUSY_MIN_ORDERS:
        hours = [0] * 24
        for r in rows:
            hours[timezone.localtime(r[0]).hour] += 1
        top = max(hours)
        start = max(range(23), key=lambda h: hours[h] + hours[h + 1])
        soon = [r for r in rows if (timezone.localtime(r[0]).hour - now.hour) % 24 <= 1]
        shops = {}
        for _, vid, name, lat, lng in soon if len(soon) >= 10 else rows:
            shops.setdefault(vid, [0, name, lat, lng])[0] += 1
        best = sorted(shops.values(), key=lambda s: (-s[0], s[1]))[:3]
        result = {'hours': [{'hour': h, 'level': 'high' if n * 3 >= top * 2 else 'medium' if n * 3 >= top else 'low'}
                            for h, n in enumerate(hours) if n],
                  'best_from': start, 'best_to': start + 2,
                  'shops': [{'name': s[1], 'latitude': s[2] and float(s[2]), 'longitude': s[3] and float(s[3])} for s in best]}
    cache.set(key, result, 3600)
    return result or None


# ── Target, level and week ────────────────────────────────────────────────
def _delivered(user):
    from orders.models import Order
    return (Order.objects.filter(delivery_partner=user, dp_status='delivered')
            .annotate(done_at=Coalesce('delivered_at', 'updated_at')))


def level(count):
    silver, gold = settings.DP_LEVEL_SILVER, settings.DP_LEVEL_GOLD
    name, nxt, need = ('gold', None, 0) if count >= gold else ('silver', 'gold', gold - count) if count >= silver else ('bronze', 'silver', silver - count)
    low, high = (silver, gold) if name == 'silver' else (0, silver)
    return {'name': name, 'deliveries': count, 'next': nxt, 'left': need,
            'progress': 1 if name == 'gold' else round((count - low) / max(1, high - low), 2)}


def week(dp, today):
    from billing.models import PartnerEarning
    from orders.models import Review
    tz = timezone.get_current_timezone()
    day = lambda d: datetime.combine(d, time.min, tz)
    first = today - timedelta(days=13)
    pay = dict(PartnerEarning.objects.filter(partner=dp.user, delivered_at__gte=day(first) - timedelta(days=1)).values_list('order_id', 'total'))
    days = {first + timedelta(days=i): [0, Decimal('0')] for i in range(14)}
    for oid, at, fee in _delivered(dp.user).filter(done_at__gte=day(first)).values_list('id', 'done_at', 'delivery_fee'):
        d = days.get(timezone.localtime(at).date())
        if d:
            d[0] += 1
            d[1] += pay.get(oid, fee or 0)
    sessions = list(OnlineSession.objects.filter(partner=dp, started_at__lt=day(today + timedelta(days=1))).exclude(ended_at__lt=day(first)))
    from .availability import online_minutes

    def part(a):
        b, span = a + timedelta(days=7), [days[a + timedelta(days=i)] for i in range(7)]
        rating = Review.objects.filter(delivery_partner=dp.user, dp_rating__isnull=False, created_at__gte=day(a),
                                       created_at__lt=day(b)).aggregate(v=Avg('dp_rating'))['v']
        return {'deliveries': sum(x[0] for x in span), 'earnings': _num(sum((x[1] for x in span), Decimal('0'))),
                'online_minutes': round(online_minutes(sessions, day(a), day(b))), 'rating': rating and round(rating, 1)}
    this = [{'date': d.isoformat(), 'deliveries': n, 'earnings': _num(v)} for d, (n, v) in list(days.items())[7:]]
    best = max(this, key=lambda x: (x['earnings'], x['deliveries']))
    return {'days': this, 'this': part(first + timedelta(days=7)), 'last': part(first), 'best': best if best['deliveries'] else None}


# ── Going home ────────────────────────────────────────────────────────────
def going_home(dp, now=None):
    return bool(dp.going_home_until and dp.going_home_until > (now or timezone.now()) and dp.home_latitude is not None)


def allows(dp, order):
    """In going home mode only orders that take the partner nearer to home are offered."""
    if not going_home(dp):
        return True
    if None in (order.delivery_latitude, order.delivery_longitude, dp.current_latitude, dp.current_longitude):
        return False
    home = (dp.home_latitude, dp.home_longitude)
    after = haversine_km(*home, float(order.delivery_latitude), float(order.delivery_longitude))
    return after <= max(HOME_KM, haversine_km(*home, dp.current_latitude, dp.current_longitude))


def home_json(dp):
    on = going_home(dp)
    return {'saved': dp.home_latitude is not None, 'on': on, 'until': dp.going_home_until.isoformat() if on else None}


def open_sos(dp):
    return PartnerSOS.objects.filter(partner=dp, ended_at__isnull=True, created_at__gte=timezone.now() - SOS_OPEN).first()


def _point(data):
    """(lat, lng), or None when they are not a real place."""
    try:
        lat, lng = float(data.get('latitude')), float(data.get('longitude'))
    except (TypeError, ValueError):
        return None
    return (lat, lng) if -90 <= lat <= 90 and -180 <= lng <= 180 else None


class _PartnerView(APIView):
    permission_classes = [IsAuthenticated]

    def partner(self, request):
        if request.user.user_type != 'delivery_partner':
            return None
        return DeliveryPartner.objects.select_related('user').filter(user=request.user).first()

    def refuse(self):
        return Response({'error': 'Not a delivery partner account'}, status=403)


class AssistantView(_PartnerView):
    def get(self, request):
        dp = self.partner(request)
        if not dp:
            return self.refuse()
        today = timezone.localdate()
        mine = _delivered(dp.user)
        done = mine.filter(done_at__date=today).count()
        return Response({
            'target': {'done': done, 'goal': settings.DP_DAILY_TARGET},
            # Monthly status: deliveries in this calendar month (founder's specification).
            'level': level(mine.filter(done_at__date__gte=today.replace(day=1)).count()),
            'bonus': progress(dp.user, today),
            'rewards': recent(dp.user),
            'busy': busy(dp.user.town),
            'week': week(dp, today),
            'home': home_json(dp),
            'sos': bool(open_sos(dp)),
            'sos_numbers': list(settings.SOS_NUMBERS),
        })


class GoingHomeView(_PartnerView):
    def post(self, request):
        dp = self.partner(request)
        if not dp:
            return self.refuse()
        fields = []
        if 'latitude' in request.data:
            place = _point(request.data)
            if not place:
                return Response({'error': 'Could not read this place.'}, status=400)
            dp.home_latitude, dp.home_longitude = place
            fields += ['home_latitude', 'home_longitude']
        if 'on' in request.data:
            on = request.data.get('on') is True
            if on and dp.home_latitude is None:
                return Response({'error': 'Save your home place first.'}, status=400)
            dp.going_home_until = timezone.now() + GOING_HOME if on else None
            fields.append('going_home_until')
        if fields:
            dp.save(update_fields=fields)
        return Response(home_json(dp))


class SOSView(_PartnerView):
    def post(self, request):
        dp = self.partner(request)
        if not dp:
            return self.refuse()
        now = timezone.now()
        if request.data.get('on') is not True:
            PartnerSOS.objects.filter(partner=dp, ended_at__isnull=True).update(ended_at=now)
            return Response({'sos': False})
        if not open_sos(dp):
            lat, lng = _point(request.data) or (dp.current_latitude, dp.current_longitude)
            PartnerSOS.objects.create(partner=dp, latitude=lat, longitude=lng)
        # Show it to admins at once, not at the next scan.
        from adminpanel.alerts import scan
        try:
            scan()
        except Exception:  # the help call must never fail because of the admin page
            import logging
            logging.getLogger(__name__).exception('Alert scan after SOS failed')
        return Response({'sos': True})
