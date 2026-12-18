"""Phase B: the live dashboard.

Read-only numbers for the towns the signed-in admin looks after:
orders, sales, cancellations, orders needing attention, restaurants,
delivery partners and refunds. Nothing here changes data.
"""
from datetime import timedelta
from decimal import Decimal
from functools import reduce
from operator import or_

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate, TruncHour
from django.utils import timezone
from rest_framework.response import Response

from delivery_partner.models import DeliveryPartner
from orders.models import Order, Refund
from orders.multi_shop_reports import kept_platform_fees
from vendors.models import Vendor

from .auth import AdminPermission
from .views import AdminView

PERIODS = {'today': 0, '7d': 7, '30d': 30}
LIVE_STATUSES = ('placed', 'accepted', 'preparing', 'dispatched')
FAILED_STATUSES = ('cancelled', 'rejected')
WAIT_ACCEPT_MIN = 10   # restaurant has not accepted after this many minutes
LATE_MIN = 60          # not delivered this long after the order was placed
MONEY = DecimalField(max_digits=14, decimal_places=2)


def town_q(field, towns):
    """Case-insensitive match on any of the towns."""
    return reduce(or_, (Q(**{f'{field}__iexact': t}) for t in towns), Q(pk__in=[]))


def allowed_towns(admin):
    """None means every town (towns given directly plus every town in the admin's regions)."""
    names = admin.town_names()
    return None if names is None else sorted(names)


def money(v):
    return str((v or Decimal('0')).quantize(Decimal('0.01')))


def change(now, before):
    if not before:
        return None
    return round((float(now) - float(before)) / float(before) * 100, 1)


def period_bounds(period, now):
    local = timezone.localtime(now)
    today_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == 'today':
        start, prev_start = today_start, today_start - timedelta(days=1)
        prev_end = now - timedelta(days=1)  # yesterday up to this time
    else:
        days = PERIODS[period]
        start = today_start - timedelta(days=days - 1)
        prev_start, prev_end = start - timedelta(days=days), start
    return start, prev_start, prev_end


def summarise(qs):
    agg = qs.aggregate(
        orders=Count('id'),
        delivered=Count('id', filter=Q(status='delivered')),
        failed=Count('id', filter=Q(status__in=FAILED_STATUSES)),
        sales=Coalesce(Sum('total_amount', filter=~Q(status__in=FAILED_STATUSES)), Value(0), output_field=MONEY),
        commission=Coalesce(Sum('commission_amount', filter=Q(status='delivered')), Value(0), output_field=MONEY),
    )
    agg['sales'] += sum(fee + gst for fee, gst in kept_platform_fees(qs).values())      # multi-shop payments
    good = agg['orders'] - agg['failed']
    agg['avg_order'] = (agg['sales'] / good) if good else Decimal('0')
    agg['cancel_rate'] = round(agg['failed'] / agg['orders'] * 100, 1) if agg['orders'] else 0.0
    return agg


class DashboardView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        admin = request.user
        now = timezone.now()
        period = request.query_params.get('period', 'today')
        if period not in PERIODS:
            period = 'today'
        scope = allowed_towns(admin)
        wanted = (request.query_params.get('town') or '').strip()
        if wanted and not admin.sees_town(wanted):
            return Response({'error': 'You do not have access to this town.'}, status=403)
        towns = [wanted] if wanted else scope  # None = all towns

        vendors = Vendor.objects.all()
        partners = DeliveryPartner.objects.select_related('user')
        # Real orders only: cash on delivery, or online orders that were paid.
        orders = Order.objects.filter(Q(payment_mode='cod') | Q(payment_status='paid'))
        refunds = Refund.objects.all()
        if towns is not None:
            vendors = vendors.filter(town_q('town', towns))
            partners = partners.filter(town_q('user__town', towns))
            orders = orders.filter(town_q('vendor__town', towns))
            refunds = refunds.filter(town_q('order__vendor__town', towns))

        start, prev_start, prev_end = period_bounds(period, now)
        cur = summarise(orders.filter(created_at__gte=start))
        prev = summarise(orders.filter(created_at__gte=prev_start, created_at__lt=prev_end))

        # Trend: by hour for today, by day otherwise.
        trunc = TruncHour if period == 'today' else TruncDate
        rows = (orders.filter(created_at__gte=start)
                .annotate(t=trunc('created_at', tzinfo=timezone.get_current_timezone()))
                .values('t')
                .annotate(n=Count('id'),
                          sales=Coalesce(Sum('total_amount', filter=~Q(status__in=FAILED_STATUSES)), Value(0), output_field=MONEY))
                .order_by('t'))
        by_key = {(r['t'].hour if period == 'today' else r['t'].isoformat()): r for r in rows}
        fees = kept_platform_fees(orders.filter(created_at__gte=start))
        for oid, at in Order.objects.filter(id__in=fees).values_list('id', 'created_at'):
            at = timezone.localtime(at)
            by_key[at.hour if period == 'today' else at.date().isoformat()]['sales'] += sum(fees[oid])
        trend = []
        if period == 'today':
            for h in range(timezone.localtime(now).hour + 1):
                r = by_key.get(h, {})
                trend.append({'label': f'{h:02d}:00', 'orders': r.get('n', 0), 'sales': money(r.get('sales'))})
        else:
            for i in range(PERIODS[period]):
                d = (timezone.localtime(start) + timedelta(days=i)).date()
                r = by_key.get(d.isoformat(), {})
                trend.append({'label': d.strftime('%d %b'), 'orders': r.get('n', 0), 'sales': money(r.get('sales'))})

        # Live: orders in progress and the ones that need someone to look.
        live = orders.filter(status__in=LIVE_STATUSES, created_at__gte=now - timedelta(hours=12))
        live_counts = dict(live.values_list('status').annotate(n=Count('id')))
        waiting = live.filter(status='placed', created_at__lte=now - timedelta(minutes=WAIT_ACCEPT_MIN))
        late = live.exclude(status='placed').filter(created_at__lte=now - timedelta(minutes=LATE_MIN))
        attention = []
        for o, reason in ([(o, 'Restaurant has not accepted') for o in waiting.select_related('vendor')[:15]] +
                          [(o, 'Running late') for o in late.select_related('vendor')[:15]]):
            attention.append({
                'order_number': o.order_number, 'shop': o.vendor.shop_name, 'town': o.vendor.town,
                'status': o.status, 'reason': reason,
                'minutes': int((now - o.created_at).total_seconds() // 60),
                'unassigned': o.dp_status == 'unassigned' and o.status in ('accepted', 'preparing'),
            })
        attention.sort(key=lambda a: -a['minutes'])

        top = (orders.filter(created_at__gte=start).exclude(status__in=FAILED_STATUSES)
               .values('vendor__shop_name', 'vendor__town')
               .annotate(n=Count('id'), sales=Sum('total_amount'))
               .order_by('-sales')[:5])

        # Towns this admin can pick from (from restaurants in their area).
        town_list = Vendor.objects.exclude(town='')
        if scope is not None:
            town_list = town_list.filter(town_q('town', scope))
        town_names = sorted({t.strip().title() for t in town_list.values_list('town', flat=True) if t and t.strip()})

        show_money = admin.can('finance.view')
        kpis = {
            'orders': {'value': cur['orders'], 'change': change(cur['orders'], prev['orders'])},
            'delivered': {'value': cur['delivered'], 'change': change(cur['delivered'], prev['delivered'])},
            'sales': {'value': money(cur['sales']), 'change': change(cur['sales'], prev['sales'])},
            'avg_order': {'value': money(cur['avg_order']), 'change': change(cur['avg_order'], prev['avg_order'])},
            'cancelled': {'value': cur['failed'], 'rate': cur['cancel_rate'], 'change': change(cur['failed'], prev['failed'])},
        }
        if show_money:
            kpis['commission'] = {'value': money(cur['commission']), 'change': change(cur['commission'], prev['commission'])}

        return Response({
            'period': period, 'town': wanted or None, 'towns': town_names, 'generated_at': now.isoformat(),
            'compare_label': 'vs yesterday at this time' if period == 'today' else f'vs previous {PERIODS[period]} days',
            'kpis': kpis,
            'live': {s: live_counts.get(s, 0) for s in LIVE_STATUSES},
            'attention': attention[:20],
            'trend': trend,
            'top_restaurants': [{'shop': t['vendor__shop_name'], 'town': t['vendor__town'], 'orders': t['n'],
                                 'sales': money(t['sales'])} for t in top],
            'restaurants': {
                'approved': vendors.filter(status='approved').count(),
                'open_now': vendors.filter(status='approved', is_open=True, is_visible=True).count(),
                'pending': vendors.filter(status='pending').count(),
            },
            'partners': {
                'approved': partners.filter(status='approved').count(),
                'online': partners.filter(status='approved', is_online=True).count(),
                'pending': partners.filter(status__in=('pending_kyc', 'pending_verification')).count(),
            },
            'refunds_waiting': refunds.filter(status='requested').count(),
        })
