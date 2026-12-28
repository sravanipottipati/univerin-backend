"""Rider pay (Phase 6): peak / rain incentive rules and partner earnings.

Founder, 11 Dec 2026: partners get the delivery amount (customer fee +
restaurant's 10% contribution); peak and rain incentives are set by admin per
town or centrally. Town rules need partners.manage for that town; all-towns
rules need the Super Admin.
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from rest_framework.response import Response

from billing.models import IncentiveRule, PartnerEarning
from orders.models import Order

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money
from .models import Town
from .partners import scoped_partners
from .reports import csv_response
from .views import AdminView

DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def can_edit(me, town):
    if not me.can('partners.manage'):
        return False
    return me.is_super_admin if not town else me.sees_town(town)


def rule_json(r, me):
    now = timezone.now()
    live = r.is_active and (not r.starts_at or r.starts_at <= now) and (not r.ends_at or now < r.ends_at)
    return {'id': r.id, 'kind': r.kind, 'name': r.name, 'town': r.town, 'amount': money(r.amount),
            'days': r.days, 'days_label': ', '.join(DAY_NAMES[d] for d in r.days) if r.days else 'Every day',
            'start_time': r.start_time and r.start_time.strftime('%H:%M'),
            'end_time': r.end_time and r.end_time.strftime('%H:%M'),
            'starts_at': r.starts_at and r.starts_at.isoformat(), 'ends_at': r.ends_at and r.ends_at.isoformat(),
            'milestones': r.milestones or [], 'is_active': r.is_active, 'live_now': live, 'ended': bool(r.ends_at and r.ends_at <= now),
            'created_by': r.created_by, 'created_at': r.created_at.isoformat(), 'can_edit': can_edit(me, r.town)}


class IncentivesView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        me = request.user
        towns = allowed_towns(me)
        rules = IncentiveRule.objects.all()[:200]
        rules = [r for r in rules if not r.town or towns is None or me.sees_town(r.town)]
        choices = [t.name for t in Town.objects.order_by('name') if me.sees_town(t.name)]
        return Response({'rules': [rule_json(r, me) for r in rules], 'towns': choices,
                         'can_manage': me.can('partners.manage'), 'can_central': me.is_super_admin and me.can('partners.manage')})

    def post(self, request):
        me = request.user
        d = request.data
        kind = d.get('kind')
        if kind not in dict(IncentiveRule.KINDS):
            return Response({'error': 'Choose peak, rain, festival or other.'}, status=400)
        town = (d.get('town') or '').strip()
        if town:
            t = Town.objects.filter(name__iexact=town).first()
            if not t:
                return Response({'error': 'Choose a town from Towns & regions, or leave it empty for all towns.'}, status=400)
            town = t.name
        if not can_edit(me, town):
            return Response({'error': 'Only the Super Admin can set an all-towns incentive.' if not town
                             else 'You cannot set incentives for this town.'}, status=403)
        try:
            amount = Decimal(str(d.get('amount')))
        except (InvalidOperation, TypeError):
            amount = Decimal('-1')
        if amount <= 0 or amount > 500:
            return Response({'error': 'Amount must be between ₹1 and ₹500 per delivery.'}, status=400)
        name = (d.get('name') or '').strip() or dict(IncentiveRule.KINDS)[kind]
        rule = IncentiveRule(kind=kind, name=name[:80], town=town, amount=amount, created_by=me.full_name or me.email)
        days = d.get('days') or []
        if not isinstance(days, list) or any(not isinstance(x, int) or x < 0 or x > 6 for x in days):
            return Response({'error': 'Days must be 0 (Mon) to 6 (Sun).'}, status=400)
        rule.days = sorted(set(days))
        st, et = d.get('start_time'), d.get('end_time')
        if st or et:
            rule.start_time, rule.end_time = parse_time(st or ''), parse_time(et or '')
            if not rule.start_time or not rule.end_time or rule.start_time == rule.end_time:
                return Response({'error': 'Give both a start and an end time (HH:MM).'}, status=400)
        hours = d.get('hours')
        if hours not in (None, ''):  # "rain now for N hours"
            try:
                hours = float(hours)
            except (TypeError, ValueError):
                hours = 0
            if not 0 < hours <= 24:
                return Response({'error': 'Hours must be between 1 and 24.'}, status=400)
            rule.starts_at = timezone.now()
            rule.ends_at = rule.starts_at + timedelta(hours=hours)
        if kind == 'festival':
            # Festival campaign (Rewards Guide, 28 Dec 2026): dates, extra per delivery, optional day milestones.
            from django.utils.dateparse import parse_datetime
            a, b = parse_datetime(str(d.get('starts_at') or '')), parse_datetime(str(d.get('ends_at') or ''))
            if not a or not b or b <= a or (b - a) > timedelta(days=31):
                return Response({'error': 'Give the festival start and end (up to 31 days).'}, status=400)
            rule.starts_at = a if timezone.is_aware(a) else timezone.make_aware(a)
            rule.ends_at = b if timezone.is_aware(b) else timezone.make_aware(b)
            try:
                steps = sorted(({'min': int(x['min']), 'amount': str(Decimal(str(x['amount'])).quantize(Decimal('1')))}
                                for x in d.get('milestones') or []), key=lambda x: x['min'])
            except (KeyError, TypeError, ValueError, InvalidOperation):
                return Response({'error': 'Each milestone needs deliveries and an amount.'}, status=400)
            if len(steps) > 3 or any(x['min'] < 1 or Decimal(x['amount']) <= 0 or Decimal(x['amount']) > 1000 for x in steps):
                return Response({'error': 'Use up to 3 milestones, each ₹1 to ₹1,000.'}, status=400)
            rule.milestones = steps
        rule.save()
        audit(request, 'incentive_created', entity='incentive', entity_id=rule.id,
              after={'kind': kind, 'name': rule.name, 'town': town or 'all towns', 'amount': str(amount),
                     'until': rule.ends_at and rule.ends_at.isoformat()})
        return Response({'ok': True, 'rule': rule_json(rule, me)})


class IncentiveActionView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request, rule_id, action):
        rule = IncentiveRule.objects.filter(id=rule_id).first()
        if not rule or (rule.town and not request.user.sees_town(rule.town)):
            return Response({'error': 'Not found'}, status=404)
        if not can_edit(request.user, rule.town):
            return Response({'error': 'You cannot change this incentive.'}, status=403)
        if action not in ('stop', 'start'):
            return Response({'error': 'Unknown action'}, status=400)
        rule.is_active = action == 'start'
        if action == 'stop' and rule.ends_at and rule.ends_at > timezone.now():
            rule.ends_at = timezone.now()
        rule.save()
        audit(request, f'incentive_{action}', entity='incentive', entity_id=rule.id,
              after={'name': rule.name, 'town': rule.town or 'all towns'})
        return Response({'ok': True, 'rule': rule_json(rule, request.user)})


def period(request, default_days=30):
    today = timezone.localdate()
    d1 = parse_date(request.query_params.get('to') or '') or today
    d0 = parse_date(request.query_params.get('from') or '') or (d1 - timedelta(days=default_days - 1))
    if d0 > d1:
        d0, d1 = d1, d0
    tz = timezone.get_current_timezone()
    return d0, d1, datetime.combine(d0, time.min, tz), datetime.combine(d1 + timedelta(days=1), time.min, tz)


class PartnerEarningsView(AdminView):
    """Earnings statement for one partner, with CSV download."""
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request, partner_id):
        dp = scoped_partners(request.user).filter(id=partner_id).first()
        if not dp:
            return Response({'error': 'Not found'}, status=404)
        d0, d1, start, end = period(request)
        rows = (PartnerEarning.objects.filter(partner_id=dp.user_id, delivered_at__gte=start, delivered_at__lt=end)
                .select_related('order', 'order__vendor'))
        table = [{'date': timezone.localtime(e.delivered_at).strftime('%d %b %Y %H:%M'),
                  'order': e.order.order_number, 'restaurant': e.order.vendor.shop_name if e.order.vendor_id else '',
                  'town': e.town, 'base_pay': money(e.base_pay), 'incentive': money(e.incentive),
                  'incentive_detail': ', '.join(f"{x['name']} ₹{x['amount']}" for x in e.incentive_detail),
                  'total': money(e.total)} for e in rows]
        # Deliveries from before Phase 6 have no saved earning: shown at their delivery fee.
        older = (Order.objects.filter(delivery_partner_id=dp.user_id, dp_status='delivered',
                                      updated_at__gte=start, updated_at__lt=end, partner_earning__isnull=True)
                 .select_related('vendor'))
        for o in older:
            table.append({'date': timezone.localtime(o.updated_at).strftime('%d %b %Y %H:%M'), 'order': o.order_number,
                          'restaurant': o.vendor.shop_name if o.vendor_id else '', 'town': o.vendor.town if o.vendor_id else '',
                          'base_pay': money(o.delivery_fee), 'incentive': '0.00', 'incentive_detail': 'Before incentives',
                          'total': money(o.delivery_fee)})
        table.sort(key=lambda r: datetime.strptime(r['date'], '%d %b %Y %H:%M'), reverse=True)
        if request.query_params.get('download') == 'csv':
            if not request.user.can('reports.export'):
                return Response({'error': 'Your role cannot download reports.'}, status=403)
            audit(request, 'report_exported', entity='partner', entity_id=dp.id, after={'report': 'partner_earnings'})
            return csv_response(f'univerin-partner-{dp.user.phone_number}-{d0}-to-{d1}.csv', table)
        totals = {k: money(sum(Decimal(r[k]) for r in table)) for k in ('base_pay', 'incentive', 'total')}
        return Response({'from': d0.isoformat(), 'to': d1.isoformat(), 'deliveries': len(table),
                         'totals': totals, 'rows': table[:200]})
