"""Buyer rewards: amounts, towns and budgets (founder, 19 Dec 2026).

Admins with the promotions permission can look; only the Super Admin changes anything,
because the rewards are UNIVERIN's own money. Every change is in the audit log.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.response import Response

from offers import invites, rewards as rw
from offers.models import BuyerReward, Invite, RewardPlan, RewardTown

from .auth import AdminPermission, audit
from .bonuses import MAX_BUDGET, clean_reason, name_of
from .dashboard import allowed_towns, money, town_q
from .models import Town
from .views import AdminView

ONLY_SUPER = 'Only the Super Admin can change buyer rewards.'


def plan_json(p):
    return {'first_amount': str(p.first_amount), 'milestones': p.milestones, 'cycle_days': p.cycle_days,
            'min_order': str(p.min_order), 'valid_days': p.valid_days,
            'order_steps': p.order_steps, 'order_cap': str(p.order_cap), 'silver_at': p.silver_at, 'silver_amount': str(p.silver_amount),
            'gold_at': p.gold_at, 'gold_amount': str(p.gold_amount), 'level_days': p.level_days,
            'invite_amount': str(p.invite_amount), 'invite_min': str(p.invite_min), 'invite_month_max': p.invite_month_max,
            'birthday_amount': str(p.birthday_amount), 'birthday_min': str(p.birthday_min), 'birthday_days': p.birthday_days}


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


def clean_part2(d, old):
    """Bigger orders, Silver and Gold. Anything not sent keeps its current value."""
    d = {**{k: old[k] for k in ('order_steps', 'order_cap', 'silver_at', 'silver_amount', 'gold_at', 'gold_amount',
                              'invite_amount', 'invite_min', 'invite_month_max',
                              'birthday_amount', 'birthday_min', 'birthday_days')},
         **{k: v for k, v in d.items() if v is not None}}
    f = {'order_cap': number(d, 'order_cap', 0, 500), 'silver_amount': number(d, 'silver_amount', 0, 500), 'gold_amount': number(d, 'gold_amount', 0, 500),
         'invite_amount': number(d, 'invite_amount', 0, 500), 'invite_min': number(d, 'invite_min', 0, 5000),
         'birthday_amount': number(d, 'birthday_amount', 0, 500), 'birthday_min': number(d, 'birthday_min', 0, 5000),
         'birthday_days': number(d, 'birthday_days', 1, 60, True),
         'invite_month_max': number(d, 'invite_month_max', 1, 1000, True),
         'silver_at': number(d, 'silver_at', 2, 200, True), 'gold_at': number(d, 'gold_at', 2, 200, True)}
    if None in f.values():
        return None, 'Bigger orders, Silver, Gold and invites: rewards must be ₹0 to ₹500, orders 2 to 200, friends in a month 1 to 1000, and birthday days 1 to 60.'
    if f['gold_at'] <= f['silver_at'] or f['gold_amount'] < f['silver_amount']:
        return None, 'Gold needs more orders than Silver, and its coupon may not be smaller.'
    if f['birthday_min'] <= f['birthday_amount']:
        return None, 'Birthday: the smallest food value must be more than the reward.'
    raw, steps = d['order_steps'], []
    if not isinstance(raw, list) or len(raw) > 6 or not all(isinstance(s, dict) for s in raw):
        return None, 'Give at most 6 rows for bigger orders.'
    for s in raw:
        low, amount = number(s, 'min', 50, 10000, True), number(s, 'amount', 1, 500)
        if low is None or amount is None:
            return None, 'Bigger orders: food value must be ₹50 to ₹10,000, and the reward ₹1 to ₹500.'
        if steps and (low <= steps[-1]['min'] or amount < Decimal(steps[-1]['amount'])):
            return None, 'Bigger orders: the food value must go up from row to row, and the reward may not go down.'
        steps.append({'min': low, 'amount': f'{amount.normalize():f}'})
    return {**f, 'order_steps': steps}, None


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
    more, error = clean_part2(d, plan_json(rw.plan_now()))
    if error:
        return None, error
    if f['min_order'] <= max([f['first_amount'], more['order_cap'], more['gold_amount'], more['invite_amount']] + [Decimal(m['amount']) for m in steps]):
        return None, 'The smallest food value must be more than the biggest reward.'
    return {**f, **more, 'milestones': steps}, None


def invites_for(towns):
    rows = Invite.objects.exclude(status='waiting').select_related('inviter', 'friend', 'order__vendor')
    if towns is not None:
        rows = rows.filter(town_q('order__vendor__town', towns))
    return [*rows.filter(status='check')[:50], *rows.exclude(status='check')[:30]]        # the ones to check first


def invite_json(i):
    person = lambda u: {'name': u.full_name, 'phone': u.phone_number or ''}
    return {'id': i.id, 'inviter': person(i.inviter), 'friend': person(i.friend), 'status': i.status, 'status_label': i.get_status_display(),
            'why': i.why, 'decided_by': i.decided_by, 'amount': money(i.amount), 'order': i.order.order_number if i.order_id else '',
            'town': i.order.vendor.town if i.order_id else '', 'at': i.created_at.isoformat()}


class InviteActionView(AdminView):
    """An invite that looks like one person with two accounts: give the rewards, or reject with a reason."""
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request, invite_id, action):
        me, reason = request.user, clean_reason(request.data)
        if not me.is_super_admin:
            return Response({'error': ONLY_SUPER}, status=403)
        if action not in ('approve', 'reject'):
            return Response({'error': 'Unknown action'}, status=400)
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        with transaction.atomic():
            i = Invite.objects.select_for_update().filter(id=invite_id).first()
            if i is None or i.status != 'check':
                return Response({'error': 'This invite is already decided.'}, status=409)
            i.status, i.why, i.decided_by = 'due' if action == 'approve' else 'rejected', reason, name_of(me)
            i.save(update_fields=['status', 'why', 'decided_by'])
            audit(request, f'invite_{action}', entity='invite', entity_id=i.id, reason=reason, before={'status': 'check'}, after={'status': i.status})
        if action == 'approve':
            invites.give_waiting()
        else:
            invites.tell_rejected(i)
        return Response({'ok': True})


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
            'can_change': me.is_super_admin, 'part2': rw.part2(), 'part3': invites.on(),
            'invites': [invite_json(i) for i in invites_for(towns)],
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
