"""Business Simulator, part 3 (founder's specification, 20 Dec 2026): real numbers, approval, and forecast against actual.

Real numbers are only READ from orders, payments and partner pay. Approving a scenario starts nothing.
"Send to UNIVERIN offers" makes an offer that waits for approval there, so it still needs its own Approve.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.response import Response

from billing.models import OrderPricingBreakdown, PartnerEarning, PartnerReward
from offers.models import UniverinOffer, UniverinOfferUse
from orders.models import Order, Refund

from .auth import AdminPermission, audit
from .models import SimulatorScenario, Town
from .sim_campaign import ONLY_SUPER, scenario_json
from .simulator import D0, current, money
from .views import AdminView

FIELDS = ('food_value', 'customer_total', 'restaurant_settlement', 'partner_compensation', 'gst_liability', 'platform_fee',
          'customer_delivery_fee', 'univerin_revenue', 'univerin_discount', 'restaurant_discount')


def day_range(request, days=30):
    today = timezone.localdate()
    end = parse_date(request.query_params.get('to') or '') or today
    start = parse_date(request.query_params.get('from') or '') or end - timedelta(days=days - 1)
    if start > end:
        start, end = end, start
    return start, end


def bounds(start, end):
    tz = timezone.get_current_timezone()
    return datetime.combine(start, time.min, tz), datetime.combine(end + timedelta(days=1), time.min, tz)


def actuals(town, start, end, values=None, offer=None):
    """What really happened in a town between two days (both included). Only reads."""
    _, saved, _ = current()
    v = {k: Decimal(x) for k, x in (values or saved).items()}
    a, b = bounds(start, end)
    days = (end - start).days + 1
    delivered = Order.objects.filter(status='delivered', delivered_at__gte=a, delivered_at__lt=b)
    if town:
        delivered = delivered.filter(vendor__town__iexact=town)
    rows = OrderPricingBreakdown.objects.filter(order__in=delivered)
    if offer is not None:
        rows = rows.filter(order__univerin_offer_use__offer=offer, order__univerin_offer_use__released_at__isnull=True)
    s = rows.aggregate(n=Count('id'), **{f: Sum(f) for f in FIELDS})
    m = lambda f: s[f] or D0
    n = s['n'] or 0
    old = delivered.filter(pricing_breakdown__isnull=True).count() if offer is None else 0
    gateway = money(m('customer_total') * v['gateway_rate'] / 100 * (1 + v['gateway_gst_rate'] / 100))
    earn = PartnerEarning.objects.filter(order__in=delivered)
    bonus = PartnerReward.objects.filter(status='approved', day__gte=start, day__lte=end)
    if town:
        bonus = bonus.filter(town__iexact=town)
    refunds = Refund.objects.filter(order__in=delivered, status__in=('approved', 'processed')).aggregate(s=Sum('amount_paise'))['s'] or 0
    rider_extra = (earn.aggregate(s=Sum('incentive'))['s'] or D0) + (D0 if offer is not None else bonus.aggregate(s=Sum('amount'))['s'] or D0)
    refunds = money(Decimal(refunds) / 100)
    income = m('univerin_revenue') + m('univerin_discount')          # before discounts and rewards
    contribution = m('univerin_revenue') - gateway - rider_extra - refunds
    fixed = money((v['manager_salary'] + v['marketing'] + v['other_costs']) * days / v['days'])
    profit = contribution - (D0 if offer is not None else fixed)
    per = money(contribution / n) if n else D0
    fixed_day = fixed / days
    return {'from': str(start), 'to': str(end), 'days': days, 'orders': n, 'old_billing_orders': old,
            'orders_per_day': str(money(Decimal(n) / days)), 'food': str(money(m('food_value'))), 'buyer_paid': str(money(m('customer_total'))),
            'to_restaurants': str(money(m('restaurant_settlement'))), 'to_riders': str(money(m('partner_compensation'))),
            'gst': str(money(m('gst_liability'))), 'platform_fees': str(money(m('platform_fee'))), 'delivery_fees': str(money(m('customer_delivery_fee'))),
            'income': str(money(income)), 'promo': str(money(m('univerin_discount'))), 'restaurant_discounts': str(money(m('restaurant_discount'))),
            'gateway': str(gateway), 'rider_extra': str(money(rider_extra)), 'refunds': str(refunds), 'contribution': str(money(contribution)),
            'fixed': str(fixed), 'profit': str(money(profit)), 'per_order': str(per),
            'break_even_per_day': (int(-(-fixed_day // per)) if per > 0 else None) if offer is None else None,
            'notes': ['Razorpay charges are an estimate from Settings until we read them from Razorpay.',
                      'Refunds are counted as UNIVERIN cost.'] +
                     ([f'{old} delivered order(s) on the old billing are not included.'] if old else [])}


class OverviewView(AdminView):
    """GET ?town=&from=&to=: real numbers of a town (or all towns)."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        if not request.user.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        start, end = day_range(request)
        town = (request.query_params.get('town') or '').strip()
        return Response({'actual': actuals(town, start, end), 'towns': list(Town.objects.order_by('name').values_list('name', flat=True))})


# ── Approval and hand-off ────────────────────────────────────────────────
MOVES = {'submit': (('draft', 'rejected'), 'submitted'), 'approve': (('submitted',), 'approved'),
         'reject': (('submitted',), 'rejected')}


class ScenarioActionView(AdminView):
    """POST submit / approve / reject {reason}. Approving starts nothing."""
    permission_classes = [AdminPermission.require('finance.view')]

    def post(self, request, scenario_id, action):
        me = request.user
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        reason = str(request.data.get('reason') or '').strip()[:300]
        if action not in MOVES:
            return Response({'error': 'Unknown action'}, status=400)
        if action == 'reject' and len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        with transaction.atomic():
            s = SimulatorScenario.objects.select_for_update().filter(id=scenario_id).first()
            if s is None:
                return Response({'error': 'Not found'}, status=404)
            allowed, new = MOVES[action]
            if s.status not in allowed:
                return Response({'error': 'This is not possible now.'}, status=409)
            before, s.status = s.status, new
            if action != 'submit':
                s.decided_by, s.decided_at, s.decision_note = me.full_name or me.email, timezone.now(), reason
            s.save()
            audit(request, f'simulation_{action}', entity='simulation', entity_id=s.id, reason=reason,
                  before={'status': before}, after={'status': new, 'name': s.name})
        return Response({'scenario': scenario_json(s)})


def handoff_error(s):
    c = s.campaign
    if s.status != 'approved':
        return 'Approve the scenario first.'
    if s.offer_id:
        return 'This scenario is already sent to UNIVERIN offers.'
    if c.get('funded_by') != 'univerin' or Decimal(c.get('discount_value') or 0) <= 0:
        return 'Only a discount paid fully by UNIVERIN can be sent to UNIVERIN offers. Set rider and reward amounts in Rider pay and Buyer rewards.'
    if c.get('free_delivery'):
        return 'Free delivery cannot be sent yet. Remove it, or set it up separately.'
    return ''


class HandoffView(AdminView):
    """POST {code, town, starts_on, model_a_only}: make the offer in UNIVERIN offers, waiting for approval. It is not live."""
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request, scenario_id):
        me, d = request.user, request.data
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        from .univerin_offers import read_offer, save_offer, snapshot
        from offers.service import CouponError
        with transaction.atomic():
            s = SimulatorScenario.objects.select_for_update().filter(id=scenario_id).first()
            if s is None:
                return Response({'error': 'Not found'}, status=404)
            error = handoff_error(s)
            if error:
                return Response({'error': error}, status=400)
            c = s.campaign
            start = parse_date(str(d.get('starts_on') or '')) or timezone.localdate()
            budget = c.get('budget') or str(money(Decimal(s.result['rows'][2]['promo'])))
            form = {'name': s.name[:80], 'code': d.get('code'), 'discount_type': c['discount_type'], 'discount_value': c['discount_value'],
                    'max_discount': c.get('max_discount') or '', 'min_order': c.get('min_order') or '0', 'budget': budget,
                    'per_buyer_limit': d.get('per_buyer_limit') or 30, 'starts_on': str(start),
                    'ends_on': str(start + timedelta(days=int(Decimal(c['days'])) - 1)), 'target': 'towns',
                    'towns': [d.get('town')] if d.get('town') else [], 'model_a_only': d.get('model_a_only', True)}
            try:
                f, vendors, products = read_offer(form)
            except CouponError as e:
                return Response({'error': str(e)}, status=400)
            o = UniverinOffer(created_by=me.full_name or me.email, proposed=True, status='pending')
            save_offer(o, f, vendors, products)
            s.offer = o
            s.save(update_fields=['offer'])
            audit(request, 'simulation_sent_to_offers', entity='simulation', entity_id=s.id, after={'offer': o.code, **snapshot(o)})
        return Response({'offer': {'id': str(o.id), 'code': o.code, 'status': o.status}})


# ── Forecast against actual ─────────────────────────────────────────────
def verdict(forecast_vs, actual_vs, enough):
    if not enough:
        return 'not_enough_data'
    if abs(actual_vs) < Decimal('100'):
        return 'break_even'
    return 'more_profit' if actual_vs > 0 else 'loss'


class ForecastActualView(AdminView):
    """GET: the saved forecast next to what really happened, for a scenario sent to UNIVERIN offers."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request, scenario_id):
        if not request.user.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        s = SimulatorScenario.objects.select_related('offer').filter(id=scenario_id).first()
        if s is None:
            return Response({'error': 'Not found'}, status=404)
        if s.offer is None:
            return Response({'error': 'Send this scenario to UNIVERIN offers first.'}, status=400)
        return Response(forecast_actual(s))


def forecast_actual(s):
    """The saved forecast next to what really happened (used by the page and the reports)."""
    o = s.offer
    town = (o.towns or [''])[0]
    start = timezone.localtime(o.starts_at).date()
    last = timezone.localtime(o.ends_at - timedelta(seconds=1)).date()
    end = min(last, timezone.localdate())
    if o.status in ('pending', 'rejected') or end < start:
        return {'state': 'not_started', 'offer': {'code': o.code, 'status': o.status}}
    days, planned = (end - start).days + 1, (last - start).days + 1
    share = Decimal(days) / planned
    forecast = s.result['rows'][2]
    before = actuals(town, start - timedelta(days=days), start - timedelta(days=1), s.values)       # same length, just before
    during = actuals(town, start, end, s.values)
    used = UniverinOfferUse.objects.filter(offer=o, released_at__isnull=True)
    cost = used.aggregate(s=Sum('discount'))['s'] or D0
    f = lambda k: money(Decimal(forecast[k]) * share)
    lines = [('orders', 'Completed orders', f('orders'), Decimal(during['orders'])),
             ('food', 'Food sold', f('food'), Decimal(during['food'])),
             ('cost', 'Offer cost', f('promo'), money(cost)),
             ('revenue', 'UNIVERIN income', f('revenue'), Decimal(during['income'])),
             ('rider', 'Rider incentives', f('rider_extra'), Decimal(during['rider_extra'])),
             ('contribution', 'UNIVERIN keeps', f('contribution'), Decimal(during['contribution'])),
             ('profit', 'Profit or loss', f('profit'), Decimal(during['profit']))]
    rows = [{'key': k, 'label': l, 'forecast': str(a), 'actual': str(b), 'change': str(money(b - a)),
             'change_pct': str(((b - a) * 100 / a).quantize(Decimal('0.1'))) if a else None} for k, l, a, b in lines]
    growth = Decimal(during['orders']) - Decimal(before['orders'])
    extra_cost = money(cost / growth) if growth > 0 else None
    enough = days >= 7 and during['orders'] >= 30
    actual_vs = Decimal(during['profit']) - Decimal(before['profit'])
    return ({'state': 'running' if end < last else 'finished', 'offer': {'code': o.code, 'status': o.status},
                     'days': days, 'planned_days': planned, 'uses': used.count(), 'rows': rows,
                     'before': {'orders': before['orders'], 'profit': before['profit'], 'from': before['from'], 'to': before['to']},
                     'order_growth': str(growth), 'cost_per_extra_order': extra_cost and str(extra_cost),
                     'profit_change': str(money(actual_vs)),
                     'result': verdict(Decimal(forecast['vs_none']) * share, actual_vs, enough),
                     'notes': ['Compared with the same number of days just before the offer. Other things (festivals, weather, new shops) '
                               'also change orders, so the extra orders are an estimate.',
                               *([] if enough else ['Wait for at least 7 days and 30 orders before deciding.']), *during['notes']]})
