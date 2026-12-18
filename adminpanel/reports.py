"""Reports (founder's document, section 18), with CSV export.

Money words are kept apart on purpose (section 18):
- GMV: everything buyers paid for orders (food, GST, fees).
- UNIVERIN revenue: commission + platform fee (before GST). Not GMV.
- Restaurant payable: what restaurants are owed. Not income.
- GST collected: owed to the government. Not income.
Orders priced with the new billing use their saved breakdown; older orders use
the money columns stored on the order.
"""
import csv
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Min, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response

from delivery_partner.models import DeliveryPartner
from orders.models import DeliveryOffer, Order, Refund
from orders.multi_shop_reports import kept_platform_fees
from vendors.models import Vendor

from .auth import audit
from .dashboard import FAILED_STATUSES, allowed_towns, money, town_q
from .models import RefundDecision, Town
from .views import AdminView

D0 = Decimal('0')


def minutes(a, b):
    """Minutes from a to b, or None when either time is missing."""
    return (b - a).total_seconds() / 60 if a and b and b >= a else None


def avg(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals)) if vals else None
GST18 = Decimal('0.18')
KINDS = {'business': 'reports.view', 'restaurants': 'reports.view', 'delivery': 'reports.view', 'finance': 'finance.view'}


def pct(a, b):
    return round(a * 100 / b, 1) if b else 0.0


def period(request):
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    try:
        start = date.fromisoformat(request.query_params.get('from') or str(today - timedelta(days=29)))
        end = date.fromisoformat(request.query_params.get('to') or str(today))
    except ValueError:
        raise ValueError('Dates must look like 2026-12-31.')
    if end < start:
        raise ValueError('The end date is before the start date.')
    if (end - start).days > 366:
        raise ValueError('Choose at most one year.')
    return (datetime.combine(start, time.min, tzinfo=tz), datetime.combine(end, time.max, tzinfo=tz), start, end)


def order_money(o):
    """Per-order figures, from the saved breakdown when there is one."""
    b = getattr(o, 'pricing_breakdown', None)
    if b is not None:
        model_a = getattr(b, 'pricing_model', 'B') == 'A'
        return {'gmv': b.customer_total, 'food': b.food_taxable_value, 'commission': b.commission,
                'platform_fee': b.platform_fee, 'gst': b.gst_liability, 'delivery_fees': b.customer_delivery_fee,
                'restaurant_payable': b.restaurant_settlement, 'partner': b.partner_compensation,
                # Model A: UNIVERIN's remaining gross margin (not commission) and its delivery allocation.
                'margin': (b.remaining_margin - b.margin_gst) if model_a else D0,
                'allocation': b.delivery_allocation if model_a else D0,
                'contribution': b.delivery_contribution,
                'offers': b.univerin_discount,
                'model': 'A' if model_a else 'B'}
    commission = o.commission_amount or D0
    return {'gmv': o.total_amount, 'food': o.subtotal or D0, 'commission': commission, 'platform_fee': o.platform_fee or D0,
            'gst': (o.gst_on_platform or D0) + (o.gst_on_delivery or D0) + commission * GST18,
            'delivery_fees': o.delivery_fee or D0,
            'restaurant_payable': (o.subtotal or D0) - commission - commission * GST18 - (o.tcs_amount or D0),
            'partner': None, 'margin': D0, 'allocation': D0, 'contribution': D0, 'offers': D0, 'model': 'B'}


class ReportView(AdminView):
    def get(self, request, kind):
        me = request.user
        if kind not in KINDS:
            return Response({'error': 'Unknown report'}, status=404)
        if not me.can(KINDS[kind]):
            return Response({'error': 'Your role cannot see this report.'}, status=403)
        want_csv = request.query_params.get('download') == 'csv'
        if want_csv and not me.can('reports.export'):
            return Response({'error': 'Your role cannot download reports.'}, status=403)
        try:
            start, end, d0, d1 = period(request)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        towns = allowed_towns(me)
        town = (request.query_params.get('town') or '').strip()
        if town:
            if not me.sees_town(town):
                return Response({'error': 'You do not have access to this town.'}, status=403)
            towns = [town.lower()]
        orders = Order.objects.filter(Q(payment_mode='cod') | Q(payment_status='paid'), created_at__range=(start, end))
        if towns is not None:
            orders = orders.filter(town_q('vendor__town', towns))
        data = getattr(self, kind)(orders, start, end, towns)
        data.update({'from': str(d0), 'to': str(d1), 'town': town or None})
        if want_csv:
            audit(request, 'report_exported', entity='report', entity_id=kind,
                  after={'from': str(d0), 'to': str(d1), 'town': town or 'all'})
            return csv_response(f'univerin-{kind}-{d0}-to-{d1}.csv', data['table'])
        return Response(data)

    # ── business ───────────────────────────────────────────────────────────
    def business(self, orders, start, end, towns):
        rows = list(orders.select_related('vendor'))
        good = [o for o in rows if o.status not in FAILED_STATUSES]
        fees = {k: fee + gst for k, (fee, gst) in kept_platform_fees(orders).items()}      # multi-shop payments
        gmv = sum((o.total_amount + fees.get(o.id, D0) for o in good), D0)
        prev_len = end - start
        prev = Order.objects.filter(Q(payment_mode='cod') | Q(payment_status='paid'),
                                    created_at__range=(start - prev_len, start))
        if towns is not None:
            prev = prev.filter(town_q('vendor__town', towns))
        prev_count = prev.count()
        buyer_ids = {o.buyer_id for o in rows}
        first = dict(Order.objects.filter(buyer_id__in=buyer_ids).values('buyer_id').annotate(f=Min('created_at'))
                     .values_list('buyer_id', 'f'))
        new_buyers = sum(1 for b in buyer_ids if first.get(b) and first[b] >= start)
        per_buyer = defaultdict(int)
        for o in rows:
            per_buyer[o.buyer_id] += 1
        repeat = sum(1 for b, n in per_buyer.items() if n > 1 or (first.get(b) and first[b] < start))
        vendors = Vendor.objects.filter(status='approved', created_at__range=(start, end))
        if towns is not None:
            vendors = vendors.filter(town_q('town', towns))
        by_town = defaultdict(lambda: {'orders': 0, 'completed': 0, 'cancelled': 0, 'gmv': D0})
        for o in rows:
            t = by_town[(o.vendor.town or '').strip().title()]
            t['orders'] += 1
            t['completed'] += o.status == 'delivered'
            t['cancelled'] += o.status in FAILED_STATUSES
            if o.status not in FAILED_STATUSES:
                t['gmv'] += o.total_amount + fees.get(o.id, D0)
        region_of = {t.name.lower(): (t.region.name if t.region else 'No region') for t in Town.objects.select_related('region')}
        table = [{'Town': name, 'Region': region_of.get(name.lower(), 'No region'), 'Orders': v['orders'],
                  'Completed': v['completed'], 'Cancelled %': pct(v['cancelled'], v['orders']),
                  'GMV (₹)': money(v['gmv']), 'Average order (₹)': money(v['gmv'] / (v['orders'] - v['cancelled'])) if v['orders'] - v['cancelled'] else '0.00'}
                 for name, v in sorted(by_town.items(), key=lambda kv: -kv[1]['gmv'])]
        return {'summary': {
            'orders': len(rows), 'completed': sum(o.status == 'delivered' for o in rows),
            'cancelled_pct': pct(sum(o.status in FAILED_STATUSES for o in rows), len(rows)),
            'gmv': money(gmv), 'average_order': money(gmv / len(good)) if good else '0.00',
            'new_buyers': new_buyers, 'repeat_buyers': repeat, 'restaurants_activated': vendors.count(),
            'order_growth_pct': pct(len(rows) - prev_count, prev_count) if prev_count else None,
        }, 'table': table}

    # ── restaurants ────────────────────────────────────────────────────────
    def restaurants(self, orders, start, end, towns):
        stats = (orders.values('vendor_id', 'vendor__shop_name', 'vendor__town', 'vendor__rating', 'vendor__total_reviews')
                 .annotate(n=Count('id'), delivered=Count('id', filter=Q(status='delivered')),
                           rejected=Count('id', filter=Q(status='rejected')),
                           cancelled=Count('id', filter=Q(status='cancelled'))))
        sales = defaultdict(lambda: D0)
        for vid, amt, st in orders.values_list('vendor_id', 'total_amount', 'status'):
            if st not in FAILED_STATUSES:
                sales[vid] += amt
        accept_min, prep_min = defaultdict(list), defaultdict(list)
        for vid, created, acc, picked in orders.values_list('vendor_id', 'created_at', 'accepted_at', 'picked_up_at'):
            accept_min[vid].append(minutes(created, acc))
            prep_min[vid].append(minutes(acc, picked))
        table = []
        for s in stats:
            good = s['n'] - s['rejected'] - s['cancelled']
            table.append({'Restaurant': s['vendor__shop_name'], 'Town': s['vendor__town'], 'Orders': s['n'],
                          'Sales (₹)': money(sales[s['vendor_id']]),
                          'Average order (₹)': money(sales[s['vendor_id']] / good) if good else '0.00',
                          'Acceptance %': pct(s['n'] - s['rejected'], s['n']),
                          'Minutes to accept': avg(accept_min[s['vendor_id']]),
                          'Minutes, accepted to picked up': avg(prep_min[s['vendor_id']]),
                          'Cancelled %': pct(s['rejected'] + s['cancelled'], s['n']),
                          'Rating': round(s['vendor__rating'] or 0, 1), 'Reviews': s['vendor__total_reviews']})
        table.sort(key=lambda r: -Decimal(r['Sales (₹)']))
        return {'summary': {'restaurants_with_orders': len(table)}, 'table': table,
                'note': 'Times are recorded from 11 Dec 2026; older orders show no time. "Accepted to picked up" '
                        'includes any wait for the delivery partner, so it is an upper limit of preparation time.'}

    # ── delivery ───────────────────────────────────────────────────────────
    def delivery(self, orders, start, end, towns):
        delivered = orders.filter(dp_status='delivered', delivery_partner__isnull=False).select_related('delivery_partner')
        per = defaultdict(lambda: {'name': '', 'town': '', 'deliveries': 0, 'minutes': [], 'ride': []})
        for o in delivered:
            p = per[o.delivery_partner_id]
            p['name'], p['town'] = o.delivery_partner.full_name, o.delivery_partner.town or ''
            p['deliveries'] += 1
            # Recorded delivery time where available; older orders use their last update.
            p['minutes'].append(minutes(o.created_at, o.delivered_at or o.updated_at))
            p['ride'].append(minutes(o.picked_up_at, o.delivered_at))
        from billing.models import PartnerEarning
        pay = (PartnerEarning.objects.filter(order__in=delivered)
               .values('partner_id').annotate(total=Sum('total'), incentive=Sum('incentive')))
        pay = {r['partner_id']: r for r in pay}
        # Assignment time: first offer to accepted offer.
        offers = DeliveryOffer.objects.filter(order__in=orders).values('order_id', 'status', 'offered_at', 'responded_at')
        first, accepted = {}, {}
        for f in offers:
            first[f['order_id']] = min(first.get(f['order_id'], f['offered_at']), f['offered_at'])
            if f['status'] == 'accepted' and f['responded_at']:
                accepted[f['order_id']] = f['responded_at']
        waits = [(accepted[k] - first[k]).total_seconds() / 60 for k in accepted if k in first]
        offer_counts = DeliveryOffer.objects.filter(order__in=orders).values('delivery_partner_id') \
            .annotate(total=Count('id'), ok=Count('id', filter=Q(status='accepted')))
        accept = {r['delivery_partner_id']: (r['ok'], r['total']) for r in offer_counts}
        all_minutes = [m for p in per.values() for m in p['minutes']]
        all_ride = [m for p in per.values() for m in p['ride']]
        table = [{'Partner': p['name'], 'Town': p['town'], 'Deliveries': p['deliveries'],
                  'Average minutes, order to delivered': avg(p['minutes']),
                  'Average minutes, pickup to delivered': avg(p['ride']),
                  'Offers accepted %': pct(*accept.get(uid, (0, 0))),
                  'Pay recorded (₹)': money(pay.get(uid, {}).get('total')),
                  'of which incentives (₹)': money(pay.get(uid, {}).get('incentive'))}
                 for uid, p in sorted(per.items(), key=lambda kv: -kv[1]['deliveries'])]
        online_now = DeliveryPartner.objects.filter(status='approved', is_online=True)
        if towns is not None:
            online_now = online_now.filter(town_q('user__town', towns))
        return {'summary': {
            'active_partners': len(per), 'completed_deliveries': delivered.count(), 'online_now': online_now.count(),
            'average_assignment_minutes': round(sum(waits) / len(waits), 1) if waits else None,
            'average_delivery_minutes': avg(all_minutes),
            'average_ride_minutes': avg(all_ride),
            'rider_pay': money(sum((r['total'] or D0) for r in pay.values())),
            'incentive_spend': money(sum((r['incentive'] or D0) for r in pay.values())),
            'cancelled_orders': orders.filter(status__in=FAILED_STATUSES).count(),
        }, 'table': table,
            'note': 'Stage times are recorded from 11 Dec 2026; older orders use their last update. '
                    'Rider pay is recorded from the Phase 6 release; older deliveries are not included.'}

    # ── finance ────────────────────────────────────────────────────────────
    def finance(self, orders, start, end, towns):
        rows = orders.exclude(status__in=FAILED_STATUSES).select_related('vendor', 'pricing_breakdown')
        tot = defaultdict(lambda: D0)
        by_town = defaultdict(lambda: defaultdict(lambda: D0))
        n = 0
        fees = kept_platform_fees(orders)      # multi-shop payments: one fee for all their orders
        for o in rows:
            m = order_money(o)
            if o.id in fees:
                fee, fee_gst = fees[o.id]
                m['platform_fee'] += fee
                m['gst'] += fee_gst
                m['gmv'] += fee + fee_gst
            n += 1
            t = by_town[(o.vendor.town or '').strip().title()]
            t['orders'] += 1
            for k in ('gmv', 'commission', 'margin', 'allocation', 'contribution', 'platform_fee', 'gst', 'delivery_fees', 'restaurant_payable', 'offers'):
                tot[k] += m[k]
                t[k] += m[k]
        paid = RefundDecision.objects.filter(stage='paid', paid_at__range=(start, end)).select_related('refund__order__vendor')
        auto = Refund.objects.filter(processing_state='completed', completed_at__range=(start, end)).select_related('order__vendor')
        if towns is not None:
            paid = paid.filter(town_q('refund__order__vendor__town', towns))
            auto = auto.filter(town_q('order__vendor__town', towns))
        refunds = sum((d.amount for d in paid), D0) + sum((Decimal(r.amount_paise or 0) / 100 for r in auto), D0)
        revenue = tot['commission'] + tot['margin'] + tot['platform_fee']
        # Delivery funding (founder's brief §8): what riders were paid vs the delivery money the orders brought in.
        from billing.models import PartnerEarning
        paid = PartnerEarning.objects.filter(order__in=rows).aggregate(t=Sum('total'), i=Sum('incentive'))
        rider_pay, bonuses = paid['t'] or D0, paid['i'] or D0
        delivery_money = tot['delivery_fees'] + tot['contribution'] + tot['allocation']
        table = [{'Town': name, 'Orders': int(v['orders']), 'GMV (₹)': money(v['gmv']),
                  'UNIVERIN revenue (₹)': money(v['commission'] + v['margin'] + v['platform_fee']),
                  'Revenue % of GMV': pct(float(v['commission'] + v['margin'] + v['platform_fee']), float(v['gmv'])),
                  'Restaurant payable (₹)': money(v['restaurant_payable']), 'GST collected (₹)': money(v['gst'])}
                 for name, v in sorted(by_town.items(), key=lambda kv: -kv[1]['gmv'])]
        return {'summary': {
            'orders': n, 'gmv': money(tot['gmv']),
            'univerin_revenue': money(revenue), 'commission': money(tot['commission']), 'platform_fees': money(tot['platform_fee']),
            'model_a_margin': money(tot['margin']), 'model_a_delivery_allocation': money(tot['allocation']),
            'delivery_funding': {
                'customer_delivery_fees': money(tot['delivery_fees']),
                'restaurant_delivery_share_model_b': money(tot['contribution']),
                'univerin_allocation_model_a': money(tot['allocation']),
                'paid_to_riders': money(rider_pay), 'of_which_bonuses': money(bonuses),
                'extra_paid_by_univerin': money(rider_pay - delivery_money),
            },
            'gst_collected': money(tot['gst']), 'restaurant_payable': money(tot['restaurant_payable']),
            'delivery_fees_collected': money(tot['delivery_fees']), 'refunds_paid': money(refunds),
            'revenue_after_refunds': money(revenue - refunds),
            # Discounts UNIVERIN paid for.
            'univerin_offers': money(tot['offers']), 'revenue_after_offers_refunds': money(revenue - tot['offers'] - refunds),
        }, 'table': table,
            'note': 'GMV is what buyers paid; it is not UNIVERIN income. Restaurant payable and GST collected are owed to others. '
                    'Payment-gateway charges, rider pay and operating expenses are not recorded yet, '
                    'so contribution margin comes with the finance phase.'}


def csv_response(filename, table):
    resp = HttpResponse(content_type='text/csv; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.write('﻿')  # Excel opens UTF-8 (₹) correctly
    if table:
        w = csv.DictWriter(resp, fieldnames=list(table[0].keys()))
        w.writeheader()
        for row in table:
            w.writerow({k: ('' if v is None else v) for k, v in row.items()})
    return resp
