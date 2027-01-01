"""Phase 7: settlements for restaurants and delivery partners.

Restaurants: delivered orders in the period → food value minus commission,
commission GST, delivery contribution and TDS (the order's saved breakdown, or
the older order columns). Partners: pay + incentives for delivered orders minus
cash-on-delivery money they collected (they hand it to UNIVERIN), so a
negative amount means the partner owes UNIVERIN.

Payouts are marked paid by hand with the bank reference (UTR) until RazorpayX
is set up. finance.view to see, finance.manage to create, approve and pay.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.response import Response

from billing.models import PartnerEarning, PartnerReward, Settlement, SettlementLine, SettlementOrder
from orders.models import Order

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money, town_q
from .reports import csv_response, order_money
from .restaurants import mask
from .views import AdminView

D0 = Decimal('0.00')


def delivered_between(d0, d1, towns):
    tz = timezone.get_current_timezone()
    start, end = datetime.combine(d0, time.min, tz), datetime.combine(d1 + timedelta(days=1), time.min, tz)
    qs = (Order.objects.filter(status='delivered')
          .annotate(done_at=Coalesce('delivered_at', 'updated_at'))
          .filter(done_at__gte=start, done_at__lt=end))
    return qs if towns is None else qs.filter(town_q('vendor__town', towns))


def build_restaurant_lines(orders):
    per = defaultdict(lambda: {'orders': [], 'food': D0, 'commission': D0, 'commission_gst': D0,
                               'contribution': D0, 'tds': D0, 'payable': D0, 'model_a_orders': 0})
    for o in orders.select_related('vendor', 'pricing_breakdown'):
        m = order_money(o)
        b = getattr(o, 'pricing_breakdown', None)
        p = per[o.vendor_id]
        p['vendor'] = o.vendor
        p['orders'].append(o)
        if m.get('model') == 'A':
            # Model A: the restaurant is paid its own price; nothing is deducted for delivery.
            p['food'] += b.seller_food_value - b.restaurant_discount
            p['tds'] += b.restaurant_tds
            p['model_a_orders'] += 1
            p['payable'] += m['restaurant_payable']
            continue
        p['food'] += m['food']
        p['commission'] += m['commission']
        if b is not None:
            p['commission_gst'] += b.commission_gst
            p['contribution'] += b.delivery_contribution
            p['tds'] += b.restaurant_tds
        else:
            p['commission_gst'] += (m['food'] - m['commission'] - m['restaurant_payable']) - (o.tcs_amount or D0)
            p['tds'] += o.tcs_amount or D0
        p['payable'] += m['restaurant_payable']
    lines = []
    for p in per.values():
        v = p['vendor']
        lines.append(dict(vendor=v, payee_name=v.shop_name, town=v.town or '', orders=p['orders'],
                          gross=p['food'], amount=p['payable'], deductions=p['food'] - p['payable'],
                          detail={**{k: money(p[k]) for k in ('commission', 'commission_gst', 'contribution', 'tds')},
                                  **({'model_a_orders': p['model_a_orders']} if p['model_a_orders'] else {})},
                          bank={'name': v.bank_account_name or '', 'account': v.bank_account_number or '',
                                'ifsc': v.bank_ifsc_code or '', 'bank': v.bank_name or '',
                                **({'warning': 'Bank details changed in the last 48 hours: confirm with the restaurant before paying.'}
                                   if v.bank_changed_at and timezone.now() - v.bank_changed_at < timedelta(hours=48) else {})}))
    return lines


def partner_bank(u):
    dp = getattr(u, 'delivery_partner', None)
    b = {'phone': u.phone_number or ''}
    if dp and dp.payout_method == 'upi':
        b.update({'method': 'UPI', 'upi': dp.upi_id})
    elif dp and dp.payout_method == 'bank':
        b.update({'method': 'Bank', 'name': dp.bank_account_name, 'account': dp.bank_account_number, 'ifsc': dp.bank_ifsc})
    if dp and dp.payout_updated_at and timezone.now() - dp.payout_updated_at < timedelta(hours=48):
        b['warning'] = 'Payout details changed in the last 48 hours: confirm with the partner before paying.'
    return b


def waiting_rewards(d1, towns):
    """Approved rewards (daily bonus) not yet in a settlement, up to this day."""
    qs = PartnerReward.objects.filter(status='approved', settlement_line__isnull=True, day__lte=d1).select_related('partner__delivery_partner')
    return list(qs if towns is None else qs.filter(town_q('town', towns)))


def build_partner_lines(orders, rewards=()):
    orders = orders.filter(delivery_partner__isnull=False).select_related('delivery_partner', 'delivery_partner__delivery_partner')
    earned = {e.order_id: e for e in PartnerEarning.objects.filter(order__in=orders)}
    per = defaultdict(lambda: {'orders': [], 'pay': D0, 'incentive': D0, 'cod': D0, 'rewards': []})
    for o in orders:
        p = per[o.delivery_partner_id]
        p['user'] = o.delivery_partner
        p['orders'].append(o)
        e = earned.get(o.id)
        if e:
            p['pay'] += e.base_pay
            p['incentive'] += e.incentive
        else:
            p['pay'] += o.delivery_fee or D0
        if o.payment_mode == 'cod':
            p['cod'] += o.total_amount or D0
    for r in rewards:
        per[r.partner_id]['user'] = r.partner
        per[r.partner_id]['rewards'].append(r)
    lines = []
    for p in per.values():
        u = p['user']
        bonus = sum((r.amount for r in p['rewards']), D0)
        gross = p['pay'] + p['incentive'] + bonus
        lines.append(dict(partner=u, payee_name=u.full_name, town=u.town or '', orders=p['orders'], rewards=p['rewards'],
                          gross=gross, deductions=p['cod'], amount=gross - p['cod'],
                          detail={'delivery_pay': money(p['pay']), 'incentives': money(p['incentive']),
                                  **({'daily_bonus': money(bonus)} if p['rewards'] else {}),
                                  'cod_cash_collected': money(p['cod'])},
                          bank=partner_bank(u)))
    return lines


def line_json(l, me, full=False):
    bank = dict(l.bank or {})
    # Founder, 30 Dec 2026: a Super Admin sees the full account number, to pay it by net banking.
    full = full or getattr(getattr(me, 'role', None), 'key', '') == 'super_admin'
    if bank.get('account') and not full:
        bank['account'] = mask(bank['account'])
    return {'id': l.id, 'payee': l.payee_name, 'town': l.town, 'orders': l.orders, 'gross': money(l.gross),
            'deductions': money(l.deductions), 'amount': money(l.amount), 'detail': l.detail, 'bank': bank,
            'status': l.status, 'paid_at': l.paid_at and l.paid_at.isoformat(), 'paid_by': l.paid_by,
            'payment_ref': l.payment_ref, 'hold_reason': l.hold_reason,
            'vendor_id': l.vendor_id and str(l.vendor_id), 'partner_user_id': l.partner_id and str(l.partner_id)}


def settlement_json(s, me, with_lines=False):
    lines = list(s.lines.all())
    payable = sum((l.amount for l in lines if l.amount > 0), D0)
    owed = sum((-l.amount for l in lines if l.amount < 0), D0)
    paid = sum((l.amount for l in lines if l.status == 'paid' and l.amount > 0), D0)
    out = {'id': s.id, 'kind': s.kind, 'kind_label': dict(Settlement.KINDS)[s.kind],
           'from': s.period_from.isoformat(), 'to': s.period_to.isoformat(), 'towns': s.towns,
           'status': s.status, 'note': s.note, 'created_by': s.created_by, 'created_at': s.created_at.isoformat(),
           'approved_by': s.approved_by, 'approved_at': s.approved_at and s.approved_at.isoformat(),
           'payees': len(lines), 'orders': sum(l.orders for l in lines),
           'to_pay': money(payable), 'to_collect': money(owed), 'paid': money(paid),
           'lines_paid': sum(1 for l in lines if l.status == 'paid'),
           'can_manage': me.can('finance.manage')}
    if with_lines:
        out['lines'] = [line_json(l, me) for l in lines]
    return out


AUTO_BY = 'Automatic (daily)'
AUTO_KEY = 'settlements-auto-last-run'


def hold_reason(ln):
    """Why an automatic line must wait for a person (missing or just-changed payout details)."""
    if ln['amount'] <= 0:
        return ''
    bank = ln.get('bank') or {}
    if ln.get('vendor') is not None and not (bank.get('account') and bank.get('ifsc')):
        return 'No bank details: ask the restaurant to add them in the app.'
    if ln.get('partner') is not None and not bank.get('method'):
        return 'No payout details: ask the partner to add UPI or bank in the app.'
    if bank.get('warning'):
        return bank['warning']
    return ''


def create_settlement(kind, d0, d1, towns, created_by, note='', auto=False):
    """Create a draft settlement for delivered orders not yet settled. None when there is nothing to settle."""
    orders = delivered_between(d0, d1, towns).exclude(settlement_links__kind=kind)
    lines = build_restaurant_lines(orders) if kind == Settlement.KIND_RESTAURANT else build_partner_lines(orders, waiting_rewards(d1, towns))
    if not lines:
        return None
    with transaction.atomic():
        s = Settlement.objects.create(kind=kind, period_from=d0, period_to=d1, towns=list(towns or []),
                                      note=note[:500], created_by=created_by)
        for ln in lines:
            reason = hold_reason(ln) if auto else ''
            obj = SettlementLine.objects.create(
                settlement=s, vendor=ln.get('vendor'), partner=ln.get('partner'), payee_name=ln['payee_name'],
                town=ln['town'], orders=len(ln['orders']), gross=ln['gross'], deductions=ln['deductions'],
                amount=ln['amount'], detail=ln['detail'], bank=ln['bank'],
                status='on_hold' if reason else 'pending', hold_reason=reason)
            SettlementOrder.objects.bulk_create([SettlementOrder(line=obj, order=o, kind=kind) for o in ln['orders']])
            ids = [r.id for r in ln.get('rewards', ())]
            if ids and PartnerReward.objects.filter(id__in=ids, status='approved', settlement_line__isnull=True).update(settlement_line=obj) != len(ids):
                raise IntegrityError('A reward was just added to another settlement.')
    return s


def run_daily(now=None):
    """T+1: after 6 AM (India time), make yesterday's restaurant and partner settlements as drafts.

    Switched on by AUTO_SETTLEMENTS_ENABLED. Runs once a day (a run that exists is never repeated).
    Admins still approve before anything is paid. Returns the settlements made.
    """
    from django.conf import settings
    if not getattr(settings, 'AUTO_SETTLEMENTS_ENABLED', False):
        return []
    now = timezone.localtime(now or timezone.now())
    if now.hour < 6:
        return []
    day = now.date() - timedelta(days=1)
    from .models import AdminSetting
    last = AdminSetting.objects.filter(key=AUTO_KEY).first()
    if last and last.value.get('day') == str(day):
        return []                                   # already done for yesterday
    made = []
    for kind in (Settlement.KIND_RESTAURANT, Settlement.KIND_PARTNER):
        if Settlement.objects.filter(kind=kind, period_from=day, period_to=day, created_by=AUTO_BY).exclude(status='cancelled').exists():
            continue
        try:
            s = create_settlement(kind, day, day, None, AUTO_BY, auto=True,
                                  note='Made automatically for yesterday\'s delivered orders. Check and approve.')
        except IntegrityError:
            continue
        if s is not None:
            auto_approve(s)
            made.append(s)
    AdminSetting.objects.update_or_create(key=AUTO_KEY, defaults={'value': {'day': str(day), 'at': now.isoformat(),
                                                                            'made': [s.id for s in made]}})
    for s in made:
        from .models import AuditLog
        AuditLog.objects.create(actor=None, actor_email='', actor_role='system', action='settlement_created',
                                entity='settlement', entity_id=str(s.id),
                                after={'kind': s.kind, 'from': str(s.period_from), 'to': str(s.period_to),
                                       'payees': s.lines.count(), 'automatic': True})
    return made


def auto_approve(s):
    """Founder (13 Dec 2026): approve automatic runs; a line above the limit waits for a person.

    AUTO_APPROVE_LIMIT (₹, default 5,000; 0 turns automatic approval off).
    """
    from django.conf import settings
    limit = Decimal(str(getattr(settings, 'SETTLEMENT_AUTO_APPROVE_LIMIT', 5000)))
    if limit <= 0:
        return
    for line in s.lines.filter(status='pending', amount__gt=limit):
        line.status = 'on_hold'
        line.hold_reason = f'Above ₹{limit:,.0f}: check the amount, then Release to pay.'
        line.save(update_fields=['status', 'hold_reason'])
    s.status, s.approved_by, s.approved_at = 'approved', f'Automatic (lines up to ₹{limit:,.0f})', timezone.now()
    s.save(update_fields=['status', 'approved_by', 'approved_at'])


BANK_FILE_COLUMNS = ('Beneficiary name', 'Account number', 'IFSC', 'UPI ID', 'Amount', 'Narration', 'Payee type', 'Town', 'Line ID')


def bank_file_rows(s):
    """Approved, pending, positive lines in a simple bulk-payment layout (one row per payee)."""
    rows = []
    for l in s.lines.all():
        if l.status != 'pending' or l.amount <= 0:
            continue
        b = l.bank or {}
        rows.append({'Beneficiary name': (b.get('name') or l.payee_name)[:60], 'Account number': b.get('account', ''),
                     'IFSC': b.get('ifsc', ''), 'UPI ID': b.get('upi', ''), 'Amount': money(l.amount),
                     'Narration': f'UNIVERIN {s.period_from:%d%b} {"REST" if s.kind == "restaurant" else "RIDER"}'.upper(),
                     'Payee type': 'Restaurant' if s.kind == 'restaurant' else 'Delivery partner',
                     'Town': l.town, 'Line ID': l.id})
    return rows


def visible(me):
    qs = Settlement.objects.prefetch_related('lines')
    towns = allowed_towns(me)
    if towns is None:
        return qs
    # Town-limited admins see runs made for their towns only.
    return [s for s in qs if s.towns and all(me.sees_town(t) for t in s.towns)]


class SettlementsView(AdminView):
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request):
        rows = list(visible(request.user))[:100]
        # What is waiting to be settled (delivered, not yet in a settlement).
        today = timezone.localdate()
        towns = allowed_towns(request.user)
        waiting = {}
        for kind in (Settlement.KIND_RESTAURANT, Settlement.KIND_PARTNER):
            qs = delivered_between(today - timedelta(days=365), today, towns).exclude(settlement_links__kind=kind)
            if kind == Settlement.KIND_PARTNER:
                qs = qs.filter(delivery_partner__isnull=False)
            waiting[kind] = qs.count()
        return Response({'settlements': [settlement_json(s, request.user) for s in rows], 'waiting_orders': waiting,
                         'can_manage': request.user.can('finance.manage')})

    def post(self, request):
        me = request.user
        if not me.can('finance.manage'):
            return Response({'error': 'Your role cannot create settlements.'}, status=403)
        kind = request.data.get('kind')
        if kind not in dict(Settlement.KINDS):
            return Response({'error': 'Choose restaurants or delivery partners.'}, status=400)
        d0, d1 = parse_date(request.data.get('from') or ''), parse_date(request.data.get('to') or '')
        if not d0 or not d1 or d0 > d1:
            return Response({'error': 'Choose a valid period.'}, status=400)
        if d1 >= timezone.localdate():
            return Response({'error': 'The period must end before today, so all its orders are finished.'}, status=400)
        towns = allowed_towns(me)
        try:
            s = create_settlement(kind, d0, d1, towns, me.full_name or me.email, note=request.data.get('note') or '')
        except IntegrityError:
            return Response({'error': 'Some of these orders were just added to another settlement. Please try again.'}, status=409)
        if s is None:
            return Response({'error': 'No delivered orders waiting to be settled in this period.'}, status=400)
        audit(request, 'settlement_created', entity='settlement', entity_id=s.id,
              after={'kind': kind, 'from': str(d0), 'to': str(d1), 'payees': s.lines.count()})
        s = Settlement.objects.prefetch_related('lines').get(id=s.id)
        return Response({'ok': True, 'settlement': settlement_json(s, me, with_lines=True)})


def get_visible(me, sid):
    s = Settlement.objects.prefetch_related('lines').filter(id=sid).first()
    if not s:
        return None
    towns = allowed_towns(me)
    if towns is not None and not (s.towns and all(me.sees_town(t) for t in s.towns)):
        return None
    return s


class SettlementDetailView(AdminView):
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request, settlement_id):
        s = get_visible(request.user, settlement_id)
        if not s:
            return Response({'error': 'Not found'}, status=404)
        if request.query_params.get('download') == 'bank':
            if s.status != 'approved':
                return Response({'error': 'Approve the settlement before downloading the bank file.'}, status=400)
            if not request.user.can('finance.manage'):
                return Response({'error': 'Your role cannot download payment files.'}, status=403)
            rows = bank_file_rows(s)
            if not rows:
                return Response({'error': 'Nothing left to pay in this settlement.'}, status=400)
            audit(request, 'settlement_bank_file', entity='settlement', entity_id=s.id,
                  after={'rows': len(rows), 'total': money(sum((Decimal(r['Amount']) for r in rows), D0))})
            return csv_response(f'univerin-bank-payments-{s.kind}-{s.period_from}-to-{s.period_to}.csv', rows)
        if request.query_params.get('download') == 'csv':
            if not request.user.can('reports.export'):
                return Response({'error': 'Your role cannot download reports.'}, status=403)
            audit(request, 'report_exported', entity='settlement', entity_id=s.id, after={'report': 'settlement'})
            table = []
            for l in s.lines.all():
                row = {'Payee': l.payee_name, 'Town': l.town, 'Orders': l.orders, 'Gross (₹)': money(l.gross),
                       'Deductions (₹)': money(l.deductions), 'Amount (₹)': money(l.amount), 'Status': l.status,
                       'UTR / reference': l.payment_ref}
                row.update({f'{k} (₹)': v for k, v in (l.detail or {}).items()})
                row.update({f'Bank {k}': v for k, v in (l.bank or {}).items()})  # full details for the bank upload
                table.append(row)
            return csv_response(f'univerin-settlement-{s.kind}-{s.period_from}-to-{s.period_to}.csv', table)
        return Response(settlement_json(s, request.user, with_lines=True))


class SettlementActionView(AdminView):
    permission_classes = [AdminPermission.require('finance.manage')]

    def post(self, request, settlement_id, action):
        me = request.user
        with transaction.atomic():
            s = get_visible(me, settlement_id)
            if not s:
                return Response({'error': 'Not found'}, status=404)
            s = Settlement.objects.select_for_update().get(id=s.id)
            if action == 'approve':
                if s.status != 'draft':
                    return Response({'error': 'Only a draft can be approved.'}, status=400)
                s.status, s.approved_by, s.approved_at = 'approved', me.full_name or me.email, timezone.now()
                s.save()
            elif action == 'cancel':
                if s.status != 'draft':
                    return Response({'error': 'Only a draft can be cancelled.'}, status=400)
                SettlementOrder.objects.filter(line__settlement=s).delete()  # frees the orders
                PartnerReward.objects.filter(settlement_line__settlement=s).update(settlement_line=None)  # and the rewards
                s.status = 'cancelled'
                s.save()
            else:
                return Response({'error': 'Unknown action'}, status=400)
            audit(request, f'settlement_{action}', entity='settlement', entity_id=s.id,
                  after={'kind': s.kind, 'from': str(s.period_from), 'to': str(s.period_to)})
        s = Settlement.objects.prefetch_related('lines').get(id=s.id)
        return Response({'ok': True, 'settlement': settlement_json(s, me, with_lines=True)})


class SettlementLineView(AdminView):
    """Mark a line paid (with the bank reference), put it on hold, or release it."""
    permission_classes = [AdminPermission.require('finance.manage')]

    def post(self, request, settlement_id, line_id, action):
        me = request.user
        s = get_visible(me, settlement_id)
        if not s:
            return Response({'error': 'Not found'}, status=404)
        if s.status != 'approved':
            return Response({'error': 'Approve the settlement before paying.'}, status=400)
        with transaction.atomic():
            line = SettlementLine.objects.select_for_update().filter(id=line_id, settlement=s).first()
            if not line:
                return Response({'error': 'Not found'}, status=404)
            before = line.status
            if action == 'paid':
                ref = (request.data.get('reference') or '').strip()
                if len(ref) < 4:
                    return Response({'error': 'Enter the bank transfer reference (UTR).'}, status=400)
                if line.status == 'paid':
                    return Response({'error': 'Already marked paid.'}, status=400)
                line.status, line.payment_ref = 'paid', ref[:100]
                line.paid_at, line.paid_by = timezone.now(), me.full_name or me.email
            elif action == 'hold':
                reason = (request.data.get('reason') or '').strip()
                if len(reason) < 5 or line.status == 'paid':
                    return Response({'error': 'Write a reason; paid lines cannot be held.'}, status=400)
                line.status, line.hold_reason = 'on_hold', reason[:300]
            elif action == 'release':
                if line.status != 'on_hold':
                    return Response({'error': 'Only a held line can be released.'}, status=400)
                line.status, line.hold_reason = 'pending', ''
            else:
                return Response({'error': 'Unknown action'}, status=400)
            line.save()
            audit(request, f'settlement_line_{action}', entity='settlement', entity_id=s.id,
                  before={'status': before}, after={'payee': line.payee_name, 'amount': money(line.amount),
                                                     'status': line.status, 'reference': line.payment_ref})
        if action == 'paid':
            tell_paid(line, s)
            from ledger.engine import post_settlement_paid, safe
            safe(post_settlement_paid, line)
        return Response({'ok': True, 'line': line_json(line, me)})


def tell_paid(line, s):
    """Founder, 30 Dec 2026: the restaurant or partner gets a message with the amount and the bank reference."""
    try:
        from orders.views import create_notification
        user = line.vendor.user if line.vendor_id else line.partner
        if user is None:
            return
        when = s.period_from.strftime('%d %b') if s.period_from == s.period_to else f"{s.period_from:%d %b} to {s.period_to:%d %b}"
        create_notification(user=user, notif_type='settlement', title=f'₹{money(line.amount)} paid to your account',
                            message=f'Your UNIVERIN earnings for {when} are paid. Bank reference (UTR): {line.payment_ref}.')
    except Exception:  # noqa: BLE001 - a message problem must never undo a payment record
        pass


class SettlementLineStatementView(AdminView):
    """Payment statement PDF of one line, to send to the restaurant or partner (founder, 24 Dec 2026)."""
    permission_classes = [AdminPermission.require('finance.view')]

    def get(self, request, settlement_id, line_id):
        s = get_visible(request.user, settlement_id)
        line = s and s.lines.filter(id=line_id).first()
        if not line:
            return Response({'error': 'Not found'}, status=404)
        from billing.statement import pdf_response
        return pdf_response(line)
