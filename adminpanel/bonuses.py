"""Daily bonus for delivery partners: amounts, towns, budgets and checks (founder, 18 Dec 2026).

Super Admin: the amounts, and switching a town on or off. Super Admin and the Town Admin:
the town's monthly budget, and rewards waiting for a check. Everything is in the audit log.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.response import Response

from billing import session_bonus as sb
from billing.models import BonusPlan, PartnerReward, TownBonus

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money, town_q
from .models import Town
from .views import AdminView

MAX_BUDGET = Decimal('1000000')


def super_can(me):
    return me.is_super_admin and me.can('partners.manage')


def name_of(me):
    return me.full_name or me.email


def clean_reason(data):
    return str(data.get('reason') or '').strip()[:300]


def clean_tiers(raw):
    """(tiers, error). Deliveries must go up, and the bonus may never go down."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 10:
        return None, 'Give between 1 and 10 milestones.'
    out = []
    for t in raw:
        try:
            at, amount = int(str(t['min'])), Decimal(str(t['amount']))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None, 'Every milestone needs a number of deliveries and an amount.'
        if not amount.is_finite() or not 1 <= at <= 100 or not 0 < amount <= 5000:
            return None, 'Deliveries must be 1 to 100, and the bonus ₹1 to ₹5,000.'
        if out and (at <= out[-1]['min'] or amount < Decimal(out[-1]['amount'])):
            return None, 'Deliveries must go up from row to row, and the bonus may not go down.'
        out.append({'min': at, 'amount': f'{amount.quantize(Decimal("0.01")).normalize():f}'})
    return out, None


def town_json(name, t, today, me):
    a, b = sb.month_of(today)
    rows = {r['status']: r for r in PartnerReward.objects.filter(town__iexact=name, day__gte=a, day__lt=b)
            .order_by().values('status').annotate(s=Sum('amount'), n=Count('id'))}
    paid = (PartnerReward.objects.filter(town__iexact=name, day__gte=a, day__lt=b, status='approved', settlement_line__status='paid')
            .aggregate(s=Sum('amount'))['s'])
    budget = t.monthly_budget if t else Decimal('10000')
    used = rows.get('approved', {}).get('s') or Decimal('0')
    return {'town': name, 'on': bool(t and t.runs_from and t.runs_until is None),
            'from': t and t.runs_from and t.runs_from.isoformat(), 'until': t and t.runs_until and t.runs_until.isoformat(),
            'budget': money(budget), 'used': money(used), 'left': money(max(Decimal('0'), budget - used)), 'paid': money(paid),
            'waiting': money(rows.get('held', {}).get('s')), 'can_budget': me.can('partners.manage') and me.sees_town(name)}


def reward_json(r):
    return {'id': r.id, 'partner': r.partner.full_name, 'phone': r.partner.phone_number or '', 'town': r.town, 'day': r.day.isoformat(),
            'deliveries': r.deliveries, 'amount': money(r.amount), 'state': sb.reward_state(r),
            'why': r.reason or r.get_reason_code_display(), 'decided_by': r.decided_by}


class BonusesView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        me, today = request.user, timezone.localdate()
        towns = allowed_towns(me)
        saved = {t.town.lower(): t for t in TownBonus.objects.all()}
        rewards = PartnerReward.objects.select_related('partner', 'settlement_line')
        if towns is not None:
            rewards = rewards.filter(town_q('town', towns))
        return Response({
            'tiers': sb.tiers_for(today),
            'next_plan': (lambda p: p and {'tiers': p.tiers, 'from': p.effective_from.isoformat()})(
                BonusPlan.objects.filter(effective_from__gt=today).order_by('effective_from', '-id').first()),
            'history': [{'tiers': p.tiers, 'from': p.effective_from.isoformat(), 'by': p.created_by, 'reason': p.reason}
                        for p in BonusPlan.objects.all()[:10]],
            'towns': [town_json(t.name, saved.get(t.name.lower()), today, me) for t in Town.objects.order_by('name') if me.sees_town(t.name)],
            'waiting': [reward_json(r) for r in rewards.filter(status='held')[:100]],
            'recent': [reward_json(r) for r in rewards.exclude(status='held')[:50]],
            'can_plan': super_can(me), 'can_manage': me.can('partners.manage'),
        })


class BonusPlanView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request):
        me = request.user
        if not super_can(me):
            return Response({'error': 'Only the Super Admin can change the bonus amounts.'}, status=403)
        tiers, error = clean_tiers(request.data.get('tiers'))
        reason = clean_reason(request.data)
        if not error and len(reason) < 5:
            error = 'Please write a reason (at least 5 characters).'
        if error:
            return Response({'error': error}, status=400)
        start = timezone.localdate() + timedelta(days=1)      # never in the middle of a day
        before = sb.tiers_for(start)
        plan = BonusPlan.objects.create(tiers=tiers, effective_from=start, reason=reason, created_by=name_of(me))
        audit(request, 'bonus_plan_changed', entity='bonus_plan', entity_id=plan.id, reason=reason,
              before={'tiers': before}, after={'tiers': tiers, 'from': str(start)})
        return Response({'ok': True, 'from': start.isoformat()})


class TownBonusView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request):
        me, d = request.user, request.data
        town = Town.objects.filter(name__iexact=str(d.get('town') or '').strip()).first()
        if town is None or not me.sees_town(town.name):
            return Response({'error': 'Choose one of your towns.'}, status=404)
        reason = clean_reason(d)
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        if 'on' in d and not super_can(me):
            return Response({'error': 'Only the Super Admin can switch the bonus on or off.'}, status=403)
        budget = None
        if 'budget' in d:
            try:
                budget = Decimal(str(d.get('budget'))).quantize(Decimal('0.01'))
            except InvalidOperation:
                budget = Decimal('-1')
            if not budget.is_finite() or not 0 <= budget <= MAX_BUDGET:
                return Response({'error': 'The monthly budget must be between ₹0 and ₹10,00,000.'}, status=400)
        today = timezone.localdate()
        with transaction.atomic():
            TownBonus.objects.get_or_create(town=town.name)
            t = TownBonus.objects.select_for_update().get(town=town.name)
            shown = lambda: {'budget': str(t.monthly_budget), 'from': str(t.runs_from or ''), 'until': str(t.runs_until or '')}
            before = shown()
            if budget is not None:
                t.monthly_budget = budget
            if d.get('on') is True and not (t.runs_from and t.runs_until is None):
                if not t.runs_on(today):
                    t.runs_from = today + timedelta(days=1)     # a full day, from midnight
                t.runs_until = None
            elif d.get('on') is False and t.runs_from and t.runs_until is None:
                if t.runs_from > today:
                    t.runs_from = None
                else:
                    t.runs_until = today                        # today was promised, so today still pays
            t.updated_by = name_of(me)
            t.save()
            audit(request, 'town_bonus_changed', entity='town_bonus', entity_id=t.id, reason=reason, before=before,
                  after={'town': t.town, **shown()})
        return Response({'ok': True, 'town': town_json(town.name, t, today, me)})


class RewardActionView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request, reward_id, action):
        me, reason = request.user, clean_reason(request.data)
        if action not in ('approve', 'reject'):
            return Response({'error': 'Unknown action'}, status=400)
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        with transaction.atomic():
            r = PartnerReward.objects.filter(id=reward_id).first()
            if r is None or not me.sees_town(r.town):
                return Response({'error': 'Not found'}, status=404)
            t = TownBonus.objects.select_for_update().filter(town__iexact=r.town).first()     # the budget, one at a time
            r = PartnerReward.objects.select_for_update(of=('self',)).select_related('partner').get(id=r.id)
            if r.status != 'held':
                return Response({'error': 'This reward is already decided.'}, status=409)
            if action == 'approve' and t and sb.committed(r.town, r.day) + r.amount > t.monthly_budget:
                return Response({'error': 'The town budget for that month is used. Increase the monthly budget first.'}, status=400)
            r.status = 'approved' if action == 'approve' else 'rejected'
            r.reason_code, r.reason, r.decided_by = 'decided', reason, name_of(me)
            r.save(update_fields=['status', 'reason_code', 'reason', 'decided_by'])
            audit(request, f'partner_reward_{action}', entity='partner_reward', entity_id=r.id, reason=reason,
                  after={'partner': r.partner.full_name, 'day': str(r.day), 'amount': str(r.amount)})
        return Response({'ok': True, 'reward': reward_json(r)})
