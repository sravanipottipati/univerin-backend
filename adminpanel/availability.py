"""Partner availability dashboard (founder's addendum B, 12 Dec 2026).

Online, available and delivering partners by town; online hours; busy hours
(partners online vs orders placed, per hour of day); unassigned orders.
Sessions are history only and are never treated as deliveries.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response

from delivery_partner.availability import ACTIVE_DP_STATUSES, close_silent_sessions, overlap_minutes
from delivery_partner.models import DeliveryPartner, OnlineSession
from orders.models import Order

from .auth import AdminPermission
from .dashboard import allowed_towns, town_q
from .views import AdminView


def tkey(name):
    return (name or '').strip().title() or 'No town'


class PartnerAvailabilityView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        try:
            close_silent_sessions()
        except Exception:
            pass
        days = max(1, min(int(request.query_params.get('days') or 7), 30))
        towns = allowed_towns(request.user)
        now = timezone.now()
        tz = timezone.get_current_timezone()
        start = datetime.combine(timezone.localdate() - timedelta(days=days - 1), time.min, tz)

        partners = DeliveryPartner.objects.filter(status='approved').select_related('user')
        orders = Order.objects.filter(created_at__gte=start)
        sessions = OnlineSession.objects.filter(Q(ended_at__isnull=True) | Q(ended_at__gte=start), started_at__lt=now)
        if towns is not None:
            partners = partners.filter(town_q('user__town', towns))
            orders = orders.filter(town_q('vendor__town', towns))
            sessions = sessions.filter(partner__in=partners)

        busy = set(Order.objects.filter(delivery_partner__isnull=False, dp_status__in=ACTIVE_DP_STATUSES)
                   .exclude(status__in=['cancelled', 'rejected', 'delivered']).values_list('delivery_partner_id', flat=True))
        rows = defaultdict(lambda: defaultdict(float))
        for dp in partners:
            r = rows[tkey(dp.user.town)]
            r['registered'] += 1
            if dp.is_online:
                r['online'] += 1
                r['available' if dp.user_id not in busy else 'delivering'] += 1
            elif dp.user_id in busy:
                r['delivering'] += 1

        town_of = {dp.id: tkey(dp.user.town) for dp in partners}
        hourly_online = [0.0] * 24   # partner-minutes per hour of day
        for s in sessions.select_related('partner__user'):
            end = s.ended_at or now
            rows[town_of.get(s.partner_id, tkey(s.town))]['online_minutes'] += overlap_minutes(s.started_at, end, start, now)
            cur = max(s.started_at, start)
            while cur < end:
                local = timezone.localtime(cur)
                nxt = min(end, cur.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
                hourly_online[local.hour] += (nxt - cur).total_seconds() / 60
                cur = nxt

        hourly_orders = [0] * 24
        for created, town in orders.values_list('created_at', 'vendor__town'):
            hourly_orders[timezone.localtime(created).hour] += 1
        delivered = (orders.filter(dp_status='delivered', delivery_partner__isnull=False)
                     .values('vendor__town').annotate(n=Count('id'), partners=Count('delivery_partner', distinct=True)))
        for d in delivered:
            r = rows[tkey(d['vendor__town'])]
            r['deliveries'] += d['n']
            r['active_partners'] += d['partners']
        unassigned = (Order.objects.filter(status__in=['accepted', 'preparing'], delivery_partner__isnull=True)
                      .exclude(dp_status='delivered'))
        if towns is not None:
            unassigned = unassigned.filter(town_q('vendor__town', towns))
        for t in unassigned.values_list('vendor__town', flat=True):
            rows[tkey(t)]['unassigned'] += 1

        table = []
        for name, r in sorted(rows.items(), key=lambda kv: (-kv[1]['online'], kv[0])):
            table.append({'town': name, 'registered': int(r['registered']), 'online': int(r['online']),
                          'available': int(r['available']), 'delivering': int(r['delivering']),
                          'unassigned_orders': int(r['unassigned']),
                          'online_hours': round(r['online_minutes'] / 60, 1), 'deliveries': int(r['deliveries']),
                          'deliveries_per_partner': round(r['deliveries'] / r['active_partners'], 1) if r['active_partners'] else 0})
        hours = [{'hour': h, 'avg_partners_online': round(hourly_online[h] / 60 / days, 1),
                  'avg_orders': round(hourly_orders[h] / days, 1)} for h in range(24)]
        busiest = sorted(hours, key=lambda x: -x['avg_orders'])[:3]
        short = [h for h in hours if h['avg_orders'] >= 1 and h['avg_partners_online'] < h['avg_orders'] / 2]
        tot = lambda k: sum(r[k] for r in table)
        return Response({
            'days': days,
            'summary': {k: tot(k) for k in ('registered', 'online', 'available', 'delivering', 'unassigned_orders', 'deliveries')}
            | {'online_hours': round(sum(r['online_hours'] for r in table), 1)},
            'towns': table, 'hours': hours,
            'busiest_hours': [h['hour'] for h in busiest if h['avg_orders'] > 0],
            'short_hours': [h['hour'] for h in short],
            'note': 'Online hours are recorded from 12 Dec 2026. A partner whose app sends no location for 30 minutes '
                    'is set offline automatically (never during a delivery). Online time never counts as a delivery.'})
