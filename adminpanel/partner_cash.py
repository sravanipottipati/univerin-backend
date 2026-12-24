"""Cash on delivery money held by delivery partners (founder, 24 Dec 2026).

A partner who delivers a cash order keeps that cash for UNIVERIN. It is taken off the partner's pay in
the next settlement; if the cash is more than the pay, the partner owes UNIVERIN the rest. An order's
cash counts as "held" until the partner's settlement line for it is marked paid, which is the same rule
the partner app uses (billing.earnings.partner_balance), so both always show the same number.

This page only reads those figures. It adds: a limit (₹2,000 unless the Super Admin changes it), an
alert when a partner goes over it, a reminder message to the partner, and a daily reminder
(switch PARTNER_CASH_REMINDERS_ENABLED).
"""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.response import Response

from billing.models import Settlement, SettlementOrder
from orders.models import Order

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money
from .models import AdminSetting
from .reports import csv_response
from .towns import canonical_town
from .views import AdminView

LIMIT_KEY = 'partner-cash-limit'
REMIND_KEY = 'partner-cash-reminded'
DEFAULT_LIMIT = Decimal('2000')
D0 = Decimal('0.00')


def cash_limit():
    row = AdminSetting.objects.filter(key=LIMIT_KEY).first()
    try:
        return Decimal(str(row.value.get('amount'))) if row else DEFAULT_LIMIT
    except Exception:
        return DEFAULT_LIMIT


def held_orders():
    """Delivered cash orders whose partner settlement line is not paid yet."""
    paid = SettlementOrder.objects.filter(order=OuterRef('pk'), kind=Settlement.KIND_PARTNER, line__status='paid')
    return (Order.objects.filter(status='delivered', payment_mode='cod', delivery_partner__isnull=False)
            .annotate(done_at=Coalesce('delivered_at', 'updated_at'), settled=Exists(paid)).filter(settled=False))


def partner_rows(towns=None, now=None):
    """One row per partner holding cash, most cash first."""
    from billing.earnings import partner_balance
    now = now or timezone.now()
    limit = cash_limit()
    per = {}
    for o in held_orders().select_related('delivery_partner'):
        u = o.delivery_partner
        if towns is not None and (canonical_town(u.town) or '').lower() not in towns:
            continue
        p = per.setdefault(u.pk, {'user': u, 'orders': 0, 'oldest': o.done_at})
        p['orders'] += 1
        p['oldest'] = min(p['oldest'], o.done_at)
    rows = []
    for p in per.values():
        u = p['user']
        b = partner_balance(u)
        cash = Decimal(str(b['cash_in_hand']))
        if cash <= 0:
            continue
        rows.append({'partner_id': str(u.pk), 'name': u.full_name, 'phone': u.phone_number, 'town': u.town or '',
                     'cash': money(cash), 'orders': p['orders'], 'unpaid_pay': b['unpaid_pay'], 'balance': b['balance'],
                     'oldest': p['oldest'].isoformat(), 'days': max(0, (now - p['oldest']).days),
                     'over_limit': cash > limit})
    rows.sort(key=lambda r: -Decimal(str(r['cash'])))
    return rows


class PartnerCashView(AdminView):
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        towns = allowed_towns(request.user)
        rows = partner_rows(None if towns is None else {t.lower() for t in towns})
        limit = cash_limit()
        if request.query_params.get('download') == 'csv':
            table = [{'Partner': r['name'], 'Phone': r['phone'], 'Town': r['town'], 'Cash held': r['cash'], 'Cash orders': r['orders'],
                      'Pay not settled': r['unpaid_pay'], 'Balance (minus = owes UNIVERIN)': r['balance'],
                      'Oldest cash order': r['oldest'][:10], 'Days held': r['days'], 'Over limit': 'Yes' if r['over_limit'] else ''}
                     for r in rows]
            return csv_response(f'univerin-partner-cash-{timezone.localdate()}.csv', table)
        total = sum((Decimal(str(r['cash'])) for r in rows), D0)
        return Response({'limit': money(limit), 'rows': rows, 'total': money(total),
                         'over': sum(1 for r in rows if r['over_limit']),
                         'can_change_limit': request.user.can('finance.manage') and allowed_towns(request.user) is None,
                         'can_remind': request.user.can('finance.manage'),
                         'reminders_on': bool(getattr(settings, 'PARTNER_CASH_REMINDERS_ENABLED', False))})


class PartnerCashLimitView(AdminView):
    """Only an admin who manages money for every town changes the limit."""
    permission_classes = [AdminPermission.require('finance.manage')]

    def post(self, request):
        if allowed_towns(request.user) is not None:
            return Response({'error': 'Only an admin for all towns can change the cash limit.'}, status=403)
        try:
            amount = Decimal(str(request.data.get('amount'))).quantize(Decimal('1'))
        except Exception:
            return Response({'error': 'Enter the limit in rupees, for example 2000.'}, status=400)
        if not Decimal('100') <= amount <= Decimal('50000'):
            return Response({'error': 'The limit must be between ₹100 and ₹50,000.'}, status=400)
        before = cash_limit()
        AdminSetting.objects.update_or_create(key=LIMIT_KEY, defaults={'value': {'amount': str(amount)}, 'updated_by': request.user})
        audit(request, 'partner_cash_limit_changed', entity='setting', entity_id=LIMIT_KEY,
              before={'amount': str(before)}, after={'amount': str(amount)}, reason=f'₹{before} → ₹{amount}')
        return Response({'ok': True, 'limit': money(amount)})


def remind(user, cash, limit):
    from orders.views import create_notification
    over = cash > limit
    create_notification(
        user, 'settlement', 'Cash to give UNIVERIN' if not over else 'Please give the cash to UNIVERIN today',
        f'You are holding ₹{cash:,.0f} from cash-on-delivery orders. '
        + (f'This is more than the ₹{limit:,.0f} limit. ' if over else '')
        + 'Please pay it to UNIVERIN (office or UPI) and keep the receipt.')


class PartnerCashRemindView(AdminView):
    permission_classes = [AdminPermission.require('finance.manage')]

    def post(self, request, partner_id):
        towns = allowed_towns(request.user)
        row = next((r for r in partner_rows(None if towns is None else {t.lower() for t in towns}) if r['partner_id'] == str(partner_id)), None)
        if row is None:
            return Response({'error': 'This partner is not holding any cash.'}, status=404)
        from users.models import User
        user = User.objects.get(pk=partner_id)
        remind(user, Decimal(row['cash']), cash_limit())
        audit(request, 'partner_cash_reminded', entity='partner', entity_id=str(partner_id), reason=f"₹{row['cash']}")
        return Response({'ok': True})


def run_daily_reminders(now=None):
    """Once a day after 10 AM (India time), remind every partner holding cash for over a day, or over the limit."""
    if not getattr(settings, 'PARTNER_CASH_REMINDERS_ENABLED', False):
        return 0
    now = timezone.localtime(now or timezone.now())
    if now.hour < 10:
        return 0
    last = AdminSetting.objects.filter(key=REMIND_KEY).first()
    if last and last.value.get('day') == str(now.date()):
        return 0
    AdminSetting.objects.update_or_create(key=REMIND_KEY, defaults={'value': {'day': str(now.date())}})
    from users.models import User
    limit, sent = cash_limit(), 0
    for r in partner_rows(now=now):
        if r['over_limit'] or r['days'] >= 1:
            remind(User.objects.get(pk=r['partner_id']), Decimal(r['cash']), limit)
            sent += 1
    return sent


def cash_problems(now=None):
    """For the alert scan: partners over the cash limit."""
    limit = cash_limit()
    out = {}
    for r in partner_rows(now=now):
        if r['over_limit']:
            out[f"partner_cash:{r['partner_id']}"] = dict(
                kind='partner_cash', severity='critical' if Decimal(r['cash']) >= 2 * limit else 'warning',
                title=f"{r['name']} is holding ₹{Decimal(r['cash']):,.0f} cash (limit ₹{limit:,.0f})",
                detail=f"Call {r['phone']} and collect it. Open Partner cash to send a reminder.",
                town=r['town'], entity='partner_cash', entity_id=r['partner_id'])
    return out
