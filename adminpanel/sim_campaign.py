"""Business Simulator, part 2: offers, rider incentives, buyer rewards and their mix, and saved scenarios.

The same period is worked out without the campaign and with it, in three cases (low, expected, high).
An offer never brings new orders by itself: the admin gives the extra orders (uplift) and we show what
uplift is needed to break even. SIMULATION ONLY: nothing real is created or changed.
"""
from decimal import Decimal, InvalidOperation

from rest_framework.response import Response

from billing.config import active_config, rules_from_config

from .auth import AdminPermission, audit
from .models import SimulatorScenario
from .simulator import D0, average, clean, current, money
from .views import AdminView

ONLY_SUPER = 'Only the Super Admin can use the Business Simulator.'
CASES = (('low', 'Low'), ('expected', 'Expected'), ('high', 'High'))
FIELDS = {   # name: (lowest, highest)
    'days': (1, 366), 'baseline_per_day': (0, 100000), 'discount_value': (0, 100000), 'max_discount': (0, 100000),
    'min_order': (0, 100000), 'univerin_share': (0, 100), 'redemption': (0, 100), 'rider_extra': (0, 1000),
    'reward': (0, 1000), 'budget': (0, 100000000), 'uplift_low': (-100, 1000), 'uplift_expected': (-100, 1000), 'uplift_high': (-100, 1000),
}
NAMES = {'days': 'Days', 'baseline_per_day': 'Orders a day now', 'discount_value': 'Discount', 'max_discount': 'Maximum discount',
         'min_order': 'Minimum food value', 'univerin_share': 'UNIVERIN share', 'redemption': 'Orders using the offer',
         'rider_extra': 'Rider incentive', 'reward': 'Rewards per order', 'budget': 'Budget',
         'uplift_low': 'Extra orders (low)', 'uplift_expected': 'Extra orders (expected)', 'uplift_high': 'Extra orders (high)'}
OPTIONAL = ('baseline_per_day', 'max_discount', 'budget')
DEFAULT_CAMPAIGN = {'days': '30', 'baseline_per_day': '', 'discount_type': 'flat', 'discount_value': '0', 'max_discount': '',
                    'min_order': '0', 'funded_by': 'univerin', 'univerin_share': '50', 'redemption': '60', 'free_delivery': False,
                    'rider_extra': '0', 'reward': '0', 'budget': '', 'uplift_low': '0', 'uplift_expected': '10', 'uplift_high': '20'}


def clean_campaign(raw):
    """(campaign, error)."""
    c = {**DEFAULT_CAMPAIGN, **{k: v for k, v in (raw or {}).items() if k in DEFAULT_CAMPAIGN}}
    if c['discount_type'] not in ('flat', 'percent'):
        return None, 'Choose ₹ off or % off.'
    if c['funded_by'] not in ('univerin', 'restaurant', 'shared'):
        return None, 'Choose who pays the discount.'
    c['free_delivery'] = c['free_delivery'] in (True, 'true', 1, '1')
    for k, (low, high) in FIELDS.items():
        if k in OPTIONAL and c[k] in ('', None):
            c[k] = ''
            continue
        try:
            d = Decimal(str(c[k]))
        except InvalidOperation:
            return None, f'{NAMES[k]}: give a number.'
        if not d.is_finite() or not low <= d <= high:
            return None, f'{NAMES[k]}: must be {low} to {high}.'
        c[k] = f'{d.normalize():f}'
    if c['discount_type'] == 'percent' and Decimal(c['discount_value']) > 100:
        return None, 'A % discount can be at most 100.'
    if not Decimal(c['uplift_low']) <= Decimal(c['uplift_expected']) <= Decimal(c['uplift_high']):
        return None, 'Extra orders: low must not be more than expected, and expected not more than high.'
    return c, None


def per_order(values, c, rules, discount_value=None):
    """(average order without the campaign, average order during it). During it some orders use the offer and
    some do not; the rider incentive is paid on all of them."""
    plain = average(values, rules)
    if discount_value is not None:
        c = {**c, 'discount_value': discount_value}
    offer = {k: c[k] for k in ('discount_type', 'discount_value', 'max_discount', 'min_order', 'funded_by', 'univerin_share', 'free_delivery')}
    offer.update(reward=c['reward'], rider_extra=c['rider_extra'])
    used = average(values, rules, offer)
    unused = average(values, rules, {'rider_extra': c['rider_extra']})
    r = Decimal(c['redemption']) / 100
    return plain, {k: used[k] * r + unused[k] * (1 - r) for k in used}


def period(values, per, orders, days):
    v = {k: Decimal(x) for k, x in values.items()}
    fixed = money((v['manager_salary'] + v['marketing'] + v['other_costs']) * Decimal(days) / v['days'])
    m = lambda k: money(per[k] * orders)
    contribution = m('contribution')
    return {'orders': str(money(orders)), 'food': str(m('food')), 'revenue': str(m('revenue')), 'promo': str(m('promo')),
            'rider_extra': str(m('rider_extra')), 'gateway': str(m('gateway')), 'contribution': str(contribution),
            'fixed': str(fixed), 'profit': str(contribution - fixed), 'per_order': str(money(per['contribution']))}


def simulate(values, c):
    rules = rules_from_config(active_config())
    days = Decimal(c['days'])
    base = Decimal(c['baseline_per_day'] or values['orders_per_day'])
    plain, mix = per_order(values, c, rules)
    without = period(values, plain, base * days, days)
    rows = [{'case': 'none', 'label': 'No campaign', 'uplift': '0', 'spend': '0.00', 'vs_none': '0.00', **without}]
    for key, label in CASES:
        u = Decimal(c[f'uplift_{key}'])
        p = period(values, mix, base * days * (1 + u / 100), days)
        p['spend'] = str(Decimal(p['promo']) + Decimal(p['rider_extra']))
        p['vs_none'] = str(Decimal(p['profit']) - Decimal(without['profit']))
        rows.append({'case': key, 'label': label, 'uplift': c[f'uplift_{key}'], **p})
    # The extra orders needed so the campaign earns at least what no campaign earns.
    need = None if mix['contribution'] <= 0 else max(D0, (plain['contribution'] / mix['contribution'] - 1) * 100)
    return {'rows': rows, 'break_even_uplift': None if need is None else str(need.quantize(Decimal('0.1'))),
            'extra_orders_needed': None if need is None else str(money(base * days * need / 100)),
            'max_discount': max_flat(values, c, rules, base, days, without) if c['discount_type'] == 'flat' else None,
            'per_order': {'without': str(money(plain['contribution'])), 'with': str(money(mix['contribution']))},
            'warnings': campaign_warnings(values, c, plain, mix, rows[2], need)}


def max_flat(values, c, rules, base, days, without):
    """The biggest ₹ discount at which the expected case still earns as much as no campaign (to the rupee)."""
    orders = base * days * (1 + Decimal(c['uplift_expected']) / 100)
    target = Decimal(without['contribution'])
    ok = lambda d: Decimal(period(values, per_order(values, c, rules, str(d))[1], orders, days)['contribution']) >= target
    if not ok(0):
        return '0'
    low, high = 0, int(Decimal(values['food_value']) * 2)
    while low < high:
        mid = (low + high + 1) // 2
        low, high = (mid, high) if ok(mid) else (low, mid - 1)
    return str(low)


def campaign_warnings(values, c, plain, mix, expected, need):
    out = []
    if mix['contribution'] < 0:
        out.append('With the campaign, every order loses money.')
    if c['budget'] and Decimal(expected['spend']) > Decimal(c['budget']):
        out.append(f"In the expected case UNIVERIN spends ₹{expected['spend']}, more than the budget of ₹{c['budget']}.")
    if need is None:
        out.append('No number of extra orders can make this campaign pay for itself.')
    elif need > Decimal(c['uplift_expected']):
        out.append(f'You expect {c["uplift_expected"]}% more orders, but {need.quantize(Decimal("0.1"))}% is needed to break even.')
    if Decimal(c['reward']) > 0:
        if Decimal(values['model_a_share']) < 100:
            out.append('Buyer rewards are left out for Model B orders, as the rewards policy says.')
        if plain['contribution'] > 0 and Decimal(c['reward']) * Decimal(c['redemption']) / 100 > plain['contribution'] * Decimal('0.15'):
            out.append('Buyer rewards are more than 15% of what an order earns, the limit in the rewards policy.')
    out.append('Extra orders are your estimate, not a promise. Not every order during a campaign is caused by it.')
    return out


def _can_send(s):
    from .sim_actual import handoff_error
    return not handoff_error(s)


def scenario_json(s, full=False):
    rows = s.result.get('rows') or []
    d = {'id': s.id, 'name': s.name, 'kind': s.kind, 'kind_label': s.get_kind_display(), 'by': s.created_by,
         'at': s.created_at.isoformat(), 'settings_version': s.settings_version, 'expected': rows[2] if len(rows) > 2 else None,
         'days': s.campaign.get('days'), 'status': s.status, 'status_label': s.get_status_display(), 'decided_by': s.decided_by, 'decision_note': s.decision_note,
         'offer': s.offer_id and {'code': s.offer.code, 'status': s.offer.status}, 'can_send': _can_send(s)}
    if full:
        d.update(campaign=s.campaign, values=s.values, result=s.result)
    return d


def read(request):
    """(values, campaign, error) from a request."""
    _, base, _ = current()
    values, error = clean(request.data.get('values'), base)
    c, error2 = clean_campaign(request.data.get('campaign'))
    return values, c, error or error2


class CampaignView(AdminView):
    """POST {values?, campaign}: work it out. Nothing is saved."""
    permission_classes = [AdminPermission.require('finance.view')]

    def post(self, request):
        if not request.user.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        values, c, error = read(request)
        if error:
            return Response({'error': error}, status=400)
        return Response({'result': simulate(values, c), 'campaign': c})


class ScenariosView(AdminView):
    """GET: saved scenarios (?ids=1,2 for up to 4 in full). POST {name, kind, values?, campaign}: save one."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        if not request.user.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        ids = [i for i in (request.query_params.get('ids') or '').split(',') if i.isdigit()][:4]
        if ids:
            return Response({'scenarios': [scenario_json(s, True) for s in SimulatorScenario.objects.filter(id__in=ids)]})
        return Response({'scenarios': [scenario_json(s) for s in SimulatorScenario.objects.select_related('offer')[:100]]})

    def post(self, request):
        me = request.user
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        values, c, error = read(request)
        name = str(request.data.get('name') or '').strip()[:80]
        if not error and len(name) < 3:
            error = 'Give the scenario a name.'
        if error:
            return Response({'error': error}, status=400)
        row, _, _ = current()
        kind = request.data.get('kind') if request.data.get('kind') in dict(SimulatorScenario.KINDS) else 'combined'
        s = SimulatorScenario.objects.create(name=name, kind=kind, campaign=c, values=values, result=simulate(values, c),
                                             settings_version=row.id if row else 0, created_by=me.full_name or me.email)
        audit(request, 'simulation_saved', entity='simulation', entity_id=s.id, after={'name': name, 'kind': kind})
        return Response({'scenario': scenario_json(s)}, status=201)
