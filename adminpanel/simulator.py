"""Business Simulator, part 1 (founder's specification, 20 Dec 2026): what one order earns, and what a town earns.

SIMULATION ONLY. It reads settings and uses the same billing engine as checkout, so its numbers match real
bills. It never creates or changes orders, payments, offers, rewards or settlements.
GST, the restaurant's money and the rider's money are never counted as UNIVERIN income.
"""
import math
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from rest_framework.response import Response

from billing.config import active_config, rules_from_config
from billing.engine import MODEL_A, MODEL_B, Discounts, LineItem, calculate

from .auth import AdminPermission, audit
from .models import SimulatorAssumptions
from .views import AdminView

D0, P = Decimal('0'), Decimal('0.01')
QUICK = (20, 30, 50, 75, 100, 150, 200)
# Starting values. Money values are rupees; shares are % of orders.
DEFAULTS = {
    'food_value': '300', 'orders_per_day': '50', 'days': '30', 'model_a_share': '100',
    'km_0_2': '50', 'km_2_4': '35', 'km_4_6': '15',
    'gateway_rate': '2', 'gateway_gst_rate': '18',
    'buyer_discount': '0', 'rider_extra': '0', 'refund_rate': '2',
    'manager_salary': '15000', 'marketing': '5000', 'other_costs': '5000',
}
LABELS = {
    'food_value': 'Average food value, restaurant price (₹)', 'orders_per_day': 'Completed orders a day', 'days': 'Days in a month',
    'model_a_share': 'Orders from Model A restaurants (%)', 'km_0_2': 'Orders 0–2 km (%)', 'km_2_4': 'Orders 2–4 km (%)',
    'km_4_6': 'Orders 4–6 km (%)', 'gateway_rate': 'Razorpay charge (% of what the buyer pays)', 'gateway_gst_rate': 'GST on the Razorpay charge (%)',
    'buyer_discount': 'UNIVERIN discount per order (₹)', 'rider_extra': 'Extra rider incentive per order (₹)',
    'refund_rate': 'Orders refunded by UNIVERIN (%)', 'manager_salary': 'Town manager salary a month (₹)',
    'marketing': 'Marketing a month (₹)', 'other_costs': 'Other town costs a month (₹)',
}
LIMITS = {'days': (1, 31), 'orders_per_day': (0, 100000), 'food_value': (1, 100000)}
PERCENT = ('model_a_share', 'km_0_2', 'km_2_4', 'km_4_6', 'gateway_rate', 'gateway_gst_rate', 'refund_rate')
KM = (('km_0_2', Decimal('1.5')), ('km_2_4', Decimal('3')), ('km_4_6', Decimal('5')))


def money(v):
    return Decimal(v).quantize(P, rounding=ROUND_HALF_UP)


def current():
    row = SimulatorAssumptions.objects.first()
    values = {**DEFAULTS, **(row.values if row else {})}
    return row, values, set(row.confirmed if row else [])


def clean(raw, base):
    """(values, error). Unknown keys are ignored; anything not sent keeps its value."""
    out = dict(base)
    for k, v in (raw or {}).items():
        if k not in DEFAULTS:
            continue
        try:
            d = Decimal(str(v))
        except InvalidOperation:
            return None, f'{LABELS[k]}: give a number.'
        low, high = LIMITS.get(k, (0, 100 if k in PERCENT else 10000000))
        if not d.is_finite() or not low <= d <= high:
            return None, f'{LABELS[k]}: must be {low} to {high}.'
        out[k] = f'{d.normalize():f}'
    if sum(Decimal(out[k]) for k, _ in KM) != 100:
        return None, 'The three distance shares must add up to 100%.'
    return out, None


def offer_amounts(offer, food_value, seller_value):
    """(UNIVERIN pays, restaurant pays) for one order, from an offer's rules."""
    if not offer or food_value < money(offer.get('min_order') or 0):
        return D0, D0
    value = Decimal(str(offer.get('discount_value') or 0))
    off = money(food_value * value / 100) if offer.get('discount_type') == 'percent' else money(value)
    if offer.get('discount_type') == 'percent' and offer.get('max_discount'):
        off = min(off, money(offer['max_discount']))
    off = min(off, food_value)
    by = offer.get('funded_by', 'univerin')
    ours = off if by == 'univerin' else D0 if by == 'restaurant' else money(off * Decimal(str(offer.get('univerin_share') or 50)) / 100)
    return ours, min(off - ours, seller_value)


def order(values, model, km, rules=None, offer=None):
    """One order, line by line. Every rupee is in one of: buyer pays, passes through, UNIVERIN income, UNIVERIN cost.
    `offer` (optional): discount rules, free_delivery, reward (₹ of buyer rewards used on this order)."""
    rules = replace(rules or rules_from_config(active_config()), pricing_model=model)
    v = {k: Decimal(x) for k, x in values.items()}
    food = money(v['food_value'])
    b = calculate([LineItem(food, 1)], km, rules)
    discount = min(money(v['buyer_discount']), b.food_value)
    ours, theirs = offer_amounts(offer, b.food_value, b.seller_food_value)
    reward = D0 if model == MODEL_B else money((offer or {}).get('reward') or 0)     # Model B: no automatic rewards
    ours = min(discount + ours + reward, b.food_value - theirs)
    if ours or theirs:
        b = calculate([LineItem(food, 1)], km, rules, Discounts(restaurant_funded=theirs, univerin_funded=ours))
    free = D0
    if (offer or {}).get('free_delivery') and b.customer_delivery_fee:
        free = b.customer_delivery_fee + b.delivery_gst                     # UNIVERIN pays it; the rider is still paid
    gateway = money((b.customer_total - free) * v['gateway_rate'] / 100)
    gateway_gst = money(gateway * v['gateway_gst_rate'] / 100)
    rider_extra = money(v['rider_extra'] + Decimal(str((offer or {}).get('rider_extra') or 0)))
    refunds = money((b.customer_total - free) * v['refund_rate'] / 100)       # a refunded order's money is UNIVERIN's loss
    income = b.commission if model == MODEL_B else b.remaining_margin - b.margin_gst
    contribution = b.univerin_revenue - free - gateway - gateway_gst - rider_extra - refunds
    a = model == MODEL_A
    lines = [
        ('buyer', 'Food the buyer sees', b.food_value), ('buyer', 'GST on food', b.restaurant_gst),
        ('buyer', 'Delivery fee' + (' (free)' if b.free_delivery else ''), b.customer_delivery_fee), ('buyer', 'GST on delivery', b.delivery_gst),
        ('buyer', 'Platform fee', b.platform_fee), ('buyer', 'GST on platform fee', b.platform_gst),
        ('buyer', 'Restaurant discount', -b.restaurant_discount), ('buyer', 'UNIVERIN discount', -b.univerin_discount),
        ('buyer', 'Free delivery', -free), ('total', 'Buyer pays', b.customer_total - free),
        ('pass', 'To the restaurant', b.restaurant_settlement), ('pass', 'To the rider', b.partner_compensation),
        ('pass', 'GST to the government', b.gst_liability),
        ('income', 'UNIVERIN margin left after rider share' if a else 'Commission (10%)', income),
        ('income', 'Platform fee', b.platform_fee),
        ('cost', 'UNIVERIN discount and rewards', -b.univerin_discount), ('cost', 'Free delivery', -free),
        ('cost', 'Razorpay charge', -gateway), ('cost', 'GST on Razorpay charge', -gateway_gst),
        ('cost', 'Extra rider incentive', -rider_extra), ('cost', 'Refunds (average)', -refunds),
        ('total', 'UNIVERIN keeps (contribution)', contribution),
    ]
    rows = [{'group': g, 'label': l, 'amount': str(money(x))} for g, l, x in lines if x or g == 'total']
    return {'model': model, 'km': str(km), 'rows': rows, 'contribution': contribution, 'buyer_pays': b.customer_total - free,
            'rider_gets': b.partner_compensation + rider_extra, 'restaurant_gets': b.restaurant_settlement,
            'revenue': b.univerin_revenue + b.univerin_discount, 'discount': b.univerin_discount,
            'costs': gateway + gateway_gst + rider_extra + refunds + free, 'food': b.food_value, 'gateway': gateway + gateway_gst,
            'rider_extra': rider_extra, 'promo': b.univerin_discount + free}


AVG_KEYS = ('contribution', 'buyer_pays', 'rider_gets', 'revenue', 'discount', 'costs', 'food', 'gateway', 'rider_extra', 'promo')


def average(values, rules=None, offer=None):
    """One average order, from the Model A / B mix and the distance mix."""
    v = {k: Decimal(x) for k, x in values.items()}
    share_a = v['model_a_share'] / 100
    total = {k: D0 for k in AVG_KEYS}
    for model, w in ((MODEL_A, share_a), (MODEL_B, 1 - share_a)):
        for key, km in KM:
            weight = w * v[key] / 100
            if weight:
                o = order(values, model, km, rules, offer)
                for k in total:
                    total[k] += o[k] * weight
    return {k: money(x) for k, x in total.items()}


def town(values, per_order, orders_per_day=None):
    v = {k: Decimal(x) for k, x in values.items()}
    n = Decimal(orders_per_day if orders_per_day is not None else v['orders_per_day'])
    fixed = v['manager_salary'] + v['marketing'] + v['other_costs']
    month = n * v['days']
    contribution = money(per_order['contribution'] * month)
    profit = contribution - money(fixed)
    return {'orders_per_day': int(n), 'orders_month': int(month), 'food_month': str(money(per_order['food'] * month)),
            'revenue_month': str(money(per_order['revenue'] * month)), 'contribution_day': str(money(per_order['contribution'] * n)),
            'contribution_month': str(contribution), 'fixed_month': str(money(fixed)), 'profit_month': str(profit),
            'profit_year': str(profit * 12), 'profit_per_order': str(money(profit / month)) if month else '0.00'}


def break_even(values, per_order):
    v = {k: Decimal(x) for k, x in values.items()}
    fixed = v['manager_salary'] + v['marketing'] + v['other_costs']
    if per_order['contribution'] <= 0:
        return None                      # every order loses money: no volume is enough
    return math.ceil(fixed / (per_order['contribution'] * v['days']))


def report(values):
    rules = rules_from_config(active_config())
    each = {m: order(values, m, Decimal('1.5'), rules) for m in (MODEL_A, MODEL_B)}
    avg = average(values, rules)
    j = lambda o: {k: (str(money(x)) if isinstance(x, Decimal) else x) for k, x in o.items()}
    return {'example': {m: j(o) for m, o in each.items()}, 'average': {k: str(x) for k, x in avg.items()},
            'town': town(values, avg), 'quick': [town(values, avg, n) for n in QUICK], 'break_even_orders_per_day': break_even(values, avg),
            'warnings': warnings(values, avg)}


def warnings(values, avg):
    out = []
    if avg['contribution'] < 0:
        out.append('Every order loses money with these numbers.')
    if Decimal(values['model_a_share']) < 100:
        out.append('Model B orders are counted at 10% commission. The CA still has to confirm the GST on commission and delivery.')
    out.append('These are forecasts, not guarantees. GST rates and the Razorpay charge wait for the CA.')
    return out


def assumptions_json(row, values, confirmed):
    return {'values': values, 'labels': LABELS, 'confirmed': sorted(confirmed), 'version': row.id if row else 0,
            'by': row.created_by if row else '', 'at': row.created_at.isoformat() if row else None}


class SimulatorView(AdminView):
    """GET: settings and the report. POST {values}: a report with changed numbers; nothing is saved."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can open the Business Simulator.'}, status=403)
        row, values, confirmed = current()
        return Response({'assumptions': assumptions_json(row, values, confirmed), 'report': report(values), 'simulation_only': True})

    def post(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can open the Business Simulator.'}, status=403)
        _, base, _ = current()
        values, error = clean(request.data.get('values'), base)
        if error:
            return Response({'error': error}, status=400)
        return Response({'report': report(values), 'values': values})


class SimulatorSettingsView(AdminView):
    """POST {values, confirmed, reason}: a new settings version."""
    permission_classes = [AdminPermission.require('finance.view')]

    def post(self, request):
        me = request.user
        if not me.is_super_admin:
            return Response({'error': 'Only the Super Admin can change simulator settings.'}, status=403)
        row, base, _ = current()
        values, error = clean(request.data.get('values'), base)
        reason = str(request.data.get('reason') or '').strip()[:300]
        if not error and len(reason) < 5:
            error = 'Please write a reason (at least 5 characters).'
        if error:
            return Response({'error': error}, status=400)
        confirmed = sorted({k for k in request.data.get('confirmed') or [] if k in DEFAULTS})
        new = SimulatorAssumptions.objects.create(values=values, confirmed=confirmed, reason=reason, created_by=me.full_name or me.email)
        audit(request, 'simulator_settings_changed', entity='simulator', entity_id=new.id, reason=reason,
              before=row.values if row else DEFAULTS, after=values)
        return Response({'assumptions': assumptions_json(new, values, set(confirmed))})
