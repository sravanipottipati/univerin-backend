"""Phase 4: commercial rules (founder's document, section 8).

Draft -> pending approval -> approved (scheduled / active / expired by dates),
or rejected / cancelled. Approval checks for conflicts at the same level and
scope, and a person cannot approve their own rule (the Super Admin may, while
the Settings switch allows it, because he is the only senior admin today).
The simulation compares current and proposed rates over the last 30 days.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Lower, Trim
from django.utils import timezone
from rest_framework.response import Response

from billing.commercial import apply_rules, live_rules, town_index
from billing.config import active_config, rules_from_config
from orders.models import Order
from vendors.models import Vendor

from .auth import AdminPermission, audit
from .dashboard import money, town_q
from .models import AdminSetting, CommercialRule, Region, Town
from .views import AdminView

SELF_APPROVAL_KEY = 'commercial-self-approval'
# Founder's brief (13 Dec 2026): percentages are allowed from 0% to 30%, inclusive.
LIMITS = {'commission_rate': (0, 30), 'contribution_rate': (0, 30), 'margin_rate': (0, 30), 'allocation_rate': (0, 30),
          'platform_fee': (0, 100), 'mov': (0, 5000)}
PERCENT = {'commission_rate', 'contribution_rate', 'margin_rate', 'allocation_rate'}


def num(v):
    """10.000 -> '10', 7.500 -> '7.5' (never '1E+1')."""
    return format(Decimal(v).normalize(), 'f')


def self_approval_allowed():
    """Emergency override: may the Super Admin approve his own COMMISSION change?
    Off unless switched on (founder, 11 Dec 2026: commission changes need a second admin)."""
    s = AdminSetting.objects.filter(key=SELF_APPROVAL_KEY).first()
    return False if s is None else bool(s.value.get('super_admin', False))


def is_senior(me):
    return me.is_super_admin or me.role.key == 'regional_admin'


def can_approve(rule, me):
    """Commission: a second senior admin (Super or Regional) approves, never the proposer
    (unless the Super Admin's override is on). Other rules: the Super Admin approves."""
    own = rule.created_by_id == me.id
    if rule.rule_type == 'commission_rate':
        return is_senior(me) and (not own or (me.is_super_admin and self_approval_allowed()))
    return me.is_super_admin


def base_rules():
    return rules_from_config(active_config())


def scope_label(r):
    return {'restaurant': lambda: r.vendor.shop_name, 'town': lambda: r.town.name,
            'region': lambda: r.region.name, 'global': lambda: 'All towns'}[r.level]()


def rule_json(r, me=None):
    data = {
        'id': r.id, 'name': r.name, 'type': r.rule_type, 'type_label': r.get_rule_type_display(),
        'level': r.level, 'scope': scope_label(r), 'value': num(r.value),
        'starts_at': r.starts_at.isoformat(), 'ends_at': r.ends_at and r.ends_at.isoformat(),
        'status': r.status, 'phase': r.phase(), 'version': r.version,
        'replaces': r.replaces_id, 'change_reason': r.change_reason,
        'created_by': r.created_by.full_name, 'created_at': r.created_at.isoformat(),
        'approved_by': r.approved_by and r.approved_by.full_name,
        'approved_at': r.approved_at and r.approved_at.isoformat(), 'decision_reason': r.decision_reason,
    }
    if me is not None:
        own = r.created_by_id == me.id
        data['can'] = {
            'submit': r.status == 'draft' and own,
            'approve': r.status == 'pending' and can_approve(r, me),
            'reject': r.status == 'pending' and (me.is_super_admin or (r.rule_type == 'commission_rate' and is_senior(me) and not own)),
            'needs_second_admin': r.rule_type == 'commission_rate',
            'cancel': r.status in ('draft', 'pending') and (own or me.is_super_admin)
            or (r.status == 'approved' and r.phase() == 'scheduled' and me.is_super_admin),
            'new_version': r.status == 'approved' and r.phase() in ('active', 'scheduled') and me.can('commercial.manage'),
        }
    return data


def visible_rules(me):
    qs = CommercialRule.objects.select_related('region', 'town', 'vendor', 'created_by', 'approved_by')
    names = me.town_names()
    if names is None:
        return qs
    my_towns = Town.objects.annotate(l=Lower(Trim('name'))).filter(l__in=list(names))
    regions = set(me.scope_regions or []) | set(my_towns.exclude(region=None).values_list('region_id', flat=True))
    return qs.filter(Q(level='global') | Q(level='region', region_id__in=regions) |
                     Q(level='town', town__in=my_towns) |
                     Q(level='restaurant', vendor__in=Vendor.objects.filter(town_q('town', list(names)))))


def parse_when(raw, end=False):
    if not raw:
        return None
    try:
        d = datetime.strptime(raw[:10], '%Y-%m-%d').date()
    except ValueError:
        raise ValueError('Dates must look like 2026-12-31.')
    return datetime.combine(d, time.max if end else time.min, tzinfo=timezone.get_current_timezone())


class RulesView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        me = request.user
        rules = list(visible_rules(me)[:300])
        base = base_rules()
        return Response({
            'rules': [rule_json(r, me) for r in rules],
            'defaults': {f: num(getattr(base, f)) for f in LIMITS},
            'default_version': base.version,
            'can_propose': me.can('commercial.manage'),
            'self_approval': self_approval_allowed(),
        })

    def post(self, request):
        """Create a draft (or a new version of an approved rule with `replaces`)."""
        me = request.user
        if not me.can('commercial.manage'):
            return Response({'error': 'Your role cannot propose commercial rules.'}, status=403)
        d = request.data
        old = None
        if d.get('replaces'):
            old = CommercialRule.objects.filter(id=d['replaces'], status='approved').first()
            if not old:
                return Response({'error': 'The rule to replace was not found.'}, status=400)
        rule_type = old.rule_type if old else d.get('type')
        level = old.level if old else d.get('level')
        if rule_type not in LIMITS or level not in dict(CommercialRule.LEVELS):
            return Response({'error': 'Choose a rule type and a level.'}, status=400)
        try:
            value = Decimal(str(d.get('value')))
        except (InvalidOperation, TypeError, ValueError):
            return Response({'error': 'Enter a number for the rate or amount.'}, status=400)
        lo, hi = LIMITS[rule_type]
        if not lo <= value <= hi:
            unit = '%' if rule_type in PERCENT else '₹'
            return Response({'error': f'Value must be between {lo} and {hi} {unit}.'}, status=400)
        if rule_type == 'allocation_rate' and not me.is_super_admin:
            return Response({'error': 'Only the Super Admin can change the Model A delivery allocation.'}, status=403)
        if rule_type in ('margin_rate', 'allocation_rate'):
            from billing.config import active_config, rules_from_config
            base = rules_from_config(active_config())
            margin = value if rule_type == 'margin_rate' else base.margin_rate
            allocation = value if rule_type == 'allocation_rate' else base.allocation_rate
            if allocation > margin:
                return Response({'error': f'The delivery allocation ({num(allocation)}%) cannot be more than the UNIVERIN margin ({num(margin)}%).'}, status=400)
        try:
            starts = parse_when(d.get('starts_on')) or timezone.now()
            ends = parse_when(d.get('ends_on'), end=True)
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        if ends and ends <= starts:
            return Response({'error': 'The end date must be after the start date.'}, status=400)
        reason = (d.get('change_reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write why this change is needed.'}, status=400)
        region = town = vendor = None
        if old:
            region, town, vendor = old.region, old.town, old.vendor
        elif level == 'region':
            region = Region.objects.filter(id=d.get('region_id')).first()
        elif level == 'town':
            town = Town.objects.filter(id=d.get('town_id')).first()
        elif level == 'restaurant':
            vendor = Vendor.objects.filter(id=d.get('vendor_id')).first()
        if (level == 'region' and not region) or (level == 'town' and not town) or (level == 'restaurant' and not vendor):
            return Response({'error': f'Choose the {level} this rule is for.'}, status=400)
        # Scope: global only for the Super Admin; others only inside their area.
        if level == 'global' and not me.is_super_admin:
            return Response({'error': 'Only the Super Admin can change global rules.'}, status=403)
        if level == 'region' and not me.scope_all and region.id not in (me.scope_regions or []):
            return Response({'error': 'This region is outside your area.'}, status=403)
        if level == 'town' and not me.sees_town(town.name):
            return Response({'error': 'This town is outside your area.'}, status=403)
        if level == 'restaurant' and not me.sees_town(vendor.town):
            return Response({'error': 'This restaurant is outside your area.'}, status=403)
        version = 1 + max([r.version for r in CommercialRule.objects.filter(
            rule_type=rule_type, level=level, region=region, town=town, vendor=vendor)] or [0])
        r = CommercialRule.objects.create(
            name=(d.get('name') or '').strip()[:120] or f'{dict(CommercialRule.TYPES)[rule_type].split(" (")[0]} v{version}',
            rule_type=rule_type, level=level, region=region, town=town, vendor=vendor, value=value,
            starts_at=starts, ends_at=ends, version=version, replaces=old, change_reason=reason, created_by=me)
        audit(request, 'commercial_rule_drafted', entity='commercial_rule', entity_id=r.id, reason=reason,
              after={'type': rule_type, 'level': level, 'scope': scope_label(r), 'value': str(value), 'version': version})
        return Response({'id': r.id}, status=201)


def conflicts(rule):
    """Approved rules at the same level and scope whose dates overlap (the replaced rule excluded)."""
    qs = (CommercialRule.objects.filter(status='approved', rule_type=rule.rule_type, level=rule.level,
                                        region_id=rule.region_id, town_id=rule.town_id, vendor_id=rule.vendor_id)
          .exclude(id=rule.id))
    if rule.replaces_id:
        qs = qs.exclude(id=rule.replaces_id)
    if rule.ends_at:
        qs = qs.filter(starts_at__lt=rule.ends_at)
    return list(qs.filter(Q(ends_at__isnull=True) | Q(ends_at__gt=rule.starts_at)))


class RuleActionView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def post(self, request, rule_id, action):
        me = request.user
        reason = (request.data.get('reason') or '').strip()
        with transaction.atomic():
            r = visible_rules(me).select_for_update(of=('self',)).filter(id=rule_id).first()
            if not r:
                return Response({'error': 'Not found'}, status=404)
            can = rule_json(r, me)['can']
            if action not in can or not can[action]:
                return Response({'error': 'You cannot do this on this rule now.'}, status=403)
            if action in ('approve', 'reject', 'cancel') and len(reason) < 5:
                return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
            before = {'status': r.status}
            if action == 'submit':
                r.status = 'pending'
            elif action == 'approve':
                clash = conflicts(r)
                if clash:
                    names = ', '.join(f'"{c.name}" v{c.version}' for c in clash)
                    return Response({'error': f'Conflicts with {names}, which covers the same dates. '
                                              'Change the dates or cancel the other rule first.'}, status=400)
                if r.starts_at < timezone.now():
                    r.starts_at = timezone.now()  # never reprices orders already placed
                r.status, r.approved_by, r.approved_at, r.decision_reason = 'approved', me, timezone.now(), reason
                if r.replaces_id:
                    old = CommercialRule.objects.select_for_update().get(id=r.replaces_id)
                    if not old.ends_at or old.ends_at > r.starts_at:
                        old.ends_at = r.starts_at
                        old.save(update_fields=['ends_at'])
            elif action == 'reject':
                r.status, r.approved_by, r.approved_at, r.decision_reason = 'rejected', me, timezone.now(), reason
            elif action == 'cancel':
                r.status, r.decision_reason = 'cancelled', reason
            else:
                return Response({'error': 'Unknown action'}, status=400)
            r.save()
            audit(request, f'commercial_rule_{action}', entity='commercial_rule', entity_id=r.id, reason=reason,
                  before=before, after={'status': r.status, 'scope': scope_label(r), 'type': r.rule_type,
                                        'value': str(r.value), 'version': r.version})
        return Response({'ok': True, 'phase': r.phase()})


class RuleSimulationView(AdminView):
    """Current vs proposed over the last 30 days of real orders in the rule's scope."""
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request, rule_id):
        r = visible_rules(request.user).filter(id=rule_id).first()
        if not r:
            return Response({'error': 'Not found'}, status=404)
        since = timezone.now() - timedelta(days=30)
        towns = town_index()
        orders = (Order.objects.filter(created_at__gte=since).filter(Q(payment_mode='cod') | Q(payment_status='paid'))
                  .exclude(status__in=('cancelled', 'rejected')).select_related('vendor', 'pricing_breakdown'))
        if r.level == 'restaurant':
            orders = orders.filter(vendor_id=r.vendor_id)
        elif r.level == 'town':
            orders = orders.filter(vendor__town__iexact=r.town.name)
        elif r.level == 'region':
            names = list(Town.objects.filter(region_id=r.region_id).values_list('name', flat=True))
            orders = orders.filter(town_q('vendor__town', names)) if names else orders.none()
        base = base_rules()
        now_rules = live_rules(exclude_id=r.id if r.status == 'approved' else None)
        proposed = live_rules(extra=r, exclude_id=r.id)
        field = r.rule_type
        n = 0
        food_total = Decimal('0')
        old_vals, new_vals = set(), set()
        univerin = restaurants = riders = buyers = Decimal('0')
        below_old = below_new = 0
        for o in orders.iterator():
            n += 1
            bd = getattr(o, 'pricing_breakdown', None)
            food = Decimal(bd.food_taxable_value) if bd else Decimal(o.subtotal or o.total_amount)
            food_total += food
            old = getattr(apply_rules(base, o.vendor, now_rules, towns)[0], field)
            new = getattr(apply_rules(base, o.vendor, proposed, towns)[0], field)
            old_vals.add(old)
            new_vals.add(new)
            if field == 'commission_rate':
                delta = food * (new - old) / 100
                univerin += delta
                restaurants -= delta * Decimal('1.18')  # restaurant also pays 18% GST on commission
            elif field == 'contribution_rate':
                delta = food * (new - old) / 100
                restaurants -= delta
                riders += delta
            elif field == 'platform_fee':
                univerin += new - old
                buyers -= (new - old) * Decimal('1.18')
            elif field == 'mov':
                below_old += food < old
                below_new += food < new
        fmt = lambda vals: ', '.join(num(v) for v in sorted(vals)) if vals else num(getattr(base, field))
        out = {
            'orders': n, 'food_value': money(food_total), 'type': field,
            'existing': fmt(old_vals), 'proposed': num(r.value),
            'starts_at': r.starts_at.isoformat(), 'period': 'last 30 days',
            'univerin': money(univerin), 'restaurants': money(restaurants), 'riders': money(riders), 'buyers': money(buyers),
        }
        if field == 'mov':
            out.update(orders_paying_delivery_before=below_old, orders_paying_delivery_after=below_new)
        return Response(out)


class SelfApprovalSettingView(AdminView):
    def put(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can change this.'}, status=403)
        allowed = bool(request.data.get('allowed'))
        AdminSetting.objects.update_or_create(key=SELF_APPROVAL_KEY, defaults={'value': {'super_admin': allowed},
                                                                              'updated_by': request.user})
        audit(request, 'commercial_self_approval_changed', entity='setting', entity_id=SELF_APPROVAL_KEY,
              after={'allowed': allowed}, reason=(request.data.get('reason') or '').strip())
        return Response({'ok': True})
