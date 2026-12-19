"""Buyer rewards: amounts, towns and budgets (founder, 19 Dec 2026).

Admins with the promotions permission can look; only the Super Admin changes anything,
because the rewards are UNIVERIN's own money. Every change is in the audit log.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.response import Response

from offers import rewards as rw
from offers.models import BuyerReward, RewardPlan, RewardTown

from .auth import AdminPermission, audit
from .bonuses import MAX_BUDGET, clean_reason, name_of
from .dashboard import allowed_towns, money, town_q
from .models import Town
from .views import AdminView

ONLY_SUPER = 'Only the Super Admin can change buyer rewards.'


def plan_json(p):
    return {'first_amount': str(p.first_amount), 'milestones': p.milestones, 'cycle_days': p.cycle_days,
            'min_order': str(p.min_order), 'valid_days': p.valid_days}


def town_json(name, t):
    b = rw.budget(t or RewardTown(town=name))
    return {'town': name, 'on': bool(t and t.is_on), **{k: money(v) for k, v in b.items()}}


def number(data, key, low, high, whole=False):
    try:
        v = Decimal(str(data.get(key)))
    except InvalidOperation:
        return None
    if not v.is_finite() or not low <= v <= high or (whole and v != int(v)):
        return None
    return int(v) if whole else v.quantize(Decimal('0.01'))


def clean_plan(d):
    """(fields, error)."""
    f = {'first_amount': number(d, 'first_amount', 0, 500), 'min_order': number(d, 'min_order', 0, 5000),
         'valid_days': number(d, 'valid_days', 7, 365, True), 'cycle_days': number(d, 'cycle_days', 7, 365, True)}
    if None in f.values():
        return None, 'Check the numbers: first order ₹0 to ₹500, smallest food value ₹0 to ₹5,000, days 7 to 365.'
    raw, steps = d.get('milestones'), []
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6 or not all(isinstance(m, dict) for m in raw):
        return None, 'Give between 1 and 6 rows for repeat orders.'
    for m in raw:
        at, amount = number(m, 'at', 2, 100, True), number(m, 'amount', 1, 500)
        if at is None or amount is None:
            return None, 'Orders must be 2 to 100, and the reward ₹1 to ₹500.'
        if steps and at <= steps[-1]['at']:
            return None, 'The number of orders must go up from row to row.'
        steps.append({'at': at, 'amount': f'{amount.normalize():f}'})
    if f['min_order'] <= max([f['first_amount']] + [Decimal(m['amount']) for m in steps]):
        return None, 'The smallest food value must be more than the biggest reward.'
    return {**f, 'milestones': steps}, None


class RewardsView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def get(self, request):
        me, now = request.user, timezone.now()
        saved = {t.town.lower(): t for t in RewardTown.objects.all()}
        towns, rows = allowed_towns(me), BuyerReward.objects.select_related('buyer', 'used_order')
        if towns is not None:
            rows = rows.filter(town_q('town', towns))
        totals = {r['status']: {'count': r['n'], 'amount': money(r['s'])}
                  for r in rows.order_by().values('status').annotate(n=Count('id'), s=Sum('amount'))}
        return Response({
            'plan': plan_json(rw.plan_now()),
            'history': [{**plan_json(p), 'by': p.created_by, 'reason': p.reason, 'at': p.created_at.isoformat()} for p in RewardPlan.objects.all()[:10]],
            'towns': [town_json(t.name, saved.get(t.name.lower())) for t in Town.objects.order_by('name') if me.sees_town(t.name)],
            'totals': totals,
            'recent': [{**rw.reward_json(r, now), 'buyer': r.buyer.full_name, 'phone': r.buyer.phone_number or ''} for r in rows[:50]],
            'can_change': me.is_super_admin,
        })


class RewardPlanView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request):
        me, reason = request.user, clean_reason(request.data)
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        fields, error = clean_plan(request.data)
        if not error and len(reason) < 5:
            error = 'Please write a reason (at least 5 characters).'
        if error:
            return Response({'error': error}, status=400)
        before = plan_json(rw.plan_now())
        plan = RewardPlan.objects.create(**fields, reason=reason, created_by=name_of(me))
        audit(request, 'reward_plan_changed', entity='reward_plan', entity_id=plan.id, reason=reason, before=before, after=plan_json(plan))
        return Response({'ok': True})


class RewardTownView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request):
        me, d, reason = request.user, request.data, clean_reason(request.data)
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        town = Town.objects.filter(name__iexact=str(d.get('town') or '').strip()).first()
        if town is None:
            return Response({'error': 'Choose a town from the list.'}, status=404)
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        limit = number(d, 'budget', 0, MAX_BUDGET) if 'budget' in d else None
        if 'budget' in d and limit is None:
            return Response({'error': 'The monthly budget must be between ₹0 and ₹10,00,000.'}, status=400)
        with transaction.atomic():
            RewardTown.objects.get_or_create(town=town.name)
            t = RewardTown.objects.select_for_update().get(town=town.name)
            shown = lambda: {'budget': str(t.monthly_budget), 'on': t.is_on}
            before = shown()
            if limit is not None:
                t.monthly_budget = limit
            if d.get('on') is True and not t.is_on:
                if t.monthly_budget <= 0:
                    return Response({'error': 'Set the monthly budget first.'}, status=400)
                t.is_on, t.on_since = True, timezone.now()        # older orders do not count
            elif d.get('on') is False:
                t.is_on = False
            t.updated_by = name_of(me)
            t.save()
            audit(request, 'reward_town_changed', entity='reward_town', entity_id=t.id, reason=reason, before=before, after={'town': t.town, **shown()})
        return Response({'ok': True, 'town': town_json(town.name, t)})
