"""Admin -> Ledger (Phase 1 Part B, 1 Jan 2027): trial balance, and a running statement for one
restaurant or one delivery partner. Read only: entries are posted by ledger/engine.py."""
from datetime import date
from decimal import Decimal

from django.db.models import Q, Sum
from rest_framework.response import Response

from ledger.models import Account, JournalLine
from ledger.engine import P

from rest_framework.permissions import BasePermission

from .auth import AdminPermission
from .views import AdminView


class CompanyBooks(BasePermission):
    """Phase 6 (1 Jan 2027): the company's books are for admins who see every town and may see money.
    A Town or Regional Admin limited to some towns does not see other towns' money here."""
    message = 'Only admins who see all towns can open the company books.'

    def has_permission(self, request, view):
        u = request.user
        return bool(getattr(u, 'is_authenticated', False) and getattr(u, 'scope_all', False) and u.can('finance.view'))

D0 = Decimal('0.00')


def day(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


class TrialBalanceView(AdminView):
    permission_classes = [CompanyBooks]

    def get(self, request):
        to = day(request.query_params.get('to'), date.today())
        town = request.query_params.get('town') or ''
        lines = JournalLine.objects.filter(entry__date__lte=to)
        if town:
            lines = lines.filter(entry__town__iexact=town)
        sums = {r['account__code']: r for r in lines.values('account__code').annotate(d=Sum('debit'), c=Sum('credit'))}
        rows, td, tc = [], D0, D0
        for a in Account.objects.order_by('code'):
            r = sums.get(a.code)
            if not r:
                continue
            net = (r['d'] or D0) - (r['c'] or D0)
            debit, credit = (net, D0) if net >= 0 else (D0, -net)
            td, tc = td + debit, tc + credit
            rows.append({'code': a.code, 'name': a.name, 'kind': a.kind, 'debit': str(debit), 'credit': str(credit)})
        return Response({'to': to.isoformat(), 'town': town, 'rows': rows,
                         'total_debit': str(td), 'total_credit': str(tc), 'balanced': td == tc})


class PartyStatementView(AdminView):
    """Restaurant (payable 2100) or rider (payable 2200, cash with rider 1210): what we owe them, line by line."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        kind = request.query_params.get('type')
        pid = request.query_params.get('id') or ''
        if kind not in ('restaurant', 'rider') or not pid:
            return Response({'error': 'Choose a restaurant or a delivery partner.'}, status=400)
        start = day(request.query_params.get('from'), date(2026, 1, 1))
        to = day(request.query_params.get('to'), date.today())
        codes = ['2100', '2900'] if kind == 'restaurant' else ['2200', '1210']
        base = JournalLine.objects.filter(party_type=kind, party_id=pid, account__code__in=codes)
        def owed(qs):     # payable credits up, cash held by the rider and payouts down
            s = qs.aggregate(d=Sum('debit'), c=Sum('credit'))
            return (s['c'] or D0) - (s['d'] or D0)
        opening = owed(base.filter(entry__date__lt=start).exclude(account__code='2900'))
        rows, running = [], opening
        for l in (base.filter(entry__date__gte=start, entry__date__lte=to).exclude(account__code='2900')
                  .select_related('entry', 'account', 'entry__order').order_by('entry__date', 'entry_id', 'id')):
            change = l.credit - l.debit
            running += change
            rows.append({'date': l.entry.date.isoformat(), 'ref': l.entry.ref, 'order': l.entry.order.order_number if l.entry.order_id else '',
                         'account': l.account.name, 'memo': l.memo, 'in': str(max(change, D0)), 'out': str(max(-change, D0)),
                         'balance': str(running), 'detail': l.detail})
        return Response({'type': kind, 'id': pid, 'from': start.isoformat(), 'to': to.isoformat(),
                         'opening': str(opening), 'closing': str(running), 'rows': rows[-500:]})


class PartiesView(AdminView):
    """Names to pick from for a statement."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        kind = request.query_params.get('type')
        q = (request.query_params.get('q') or '').strip()
        if kind == 'restaurant':
            from vendors.models import Vendor
            qs = Vendor.objects.filter(status='approved')
            if q:
                qs = qs.filter(Q(shop_name__icontains=q) | Q(town__icontains=q))
            return Response({'parties': [{'id': str(v.id), 'name': v.shop_name, 'town': v.town} for v in qs.order_by('shop_name')[:50]]})
        if kind == 'rider':
            from delivery_partner.models import DeliveryPartner
            qs = DeliveryPartner.objects.select_related('user').filter(status__in=('approved', 'on_hold'))
            if q:
                qs = qs.filter(Q(user__full_name__icontains=q) | Q(user__phone_number__icontains=q))
            return Response({'parties': [{'id': str(dp.user_id), 'name': dp.user.full_name, 'town': dp.user.town or ''}
                                         for dp in qs.order_by('user__full_name')[:50]]})
        return Response({'parties': []})


# ── Phase 2: GST reports and filed months (1 Jan 2027) ──────────────────────
import csv
from io import StringIO

from django.http import HttpResponse
from django.utils import timezone

from ledger.models import TaxLine, TaxPeriod

from .auth import audit

KIND_NAMES = dict(TaxLine.KINDS)


def month_range(value):
    try:
        y, m = (int(x) for x in (value or '').split('-'))
        start = date(y, m, 1)
    except (ValueError, TypeError):
        t = date.today()
        start = date(t.year, t.month, 1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, end


class GstReportView(AdminView):
    """Output GST by kind and section, input GST from the ledger, and what is payable (document 8 and 16)."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        start, end = month_range(request.query_params.get('month'))
        lines = TaxLine.objects.filter(date__gte=start, date__lt=end)
        if request.query_params.get('export') == 'csv':
            out = StringIO()
            w = csv.writer(out)
            w.writerow(['Date', 'Order', 'Invoice / credit note', 'Supply', 'Section', 'SAC', 'Rate %', 'Taxable value',
                        'CGST', 'SGST', 'IGST', 'Place of supply', 'Town'])
            for l in lines.select_related('order').order_by('date', 'id'):
                w.writerow([l.date, l.order.order_number, l.invoice_number, KIND_NAMES.get(l.kind, l.kind), l.section, l.sac,
                            l.rate, l.taxable_value, l.cgst, l.sgst, l.igst, l.place_of_supply, l.town])
            resp = HttpResponse(out.getvalue(), content_type='text/csv')
            resp['Content-Disposition'] = f'attachment; filename="UNIVERIN GST {start:%Y-%m}.csv"'
            return resp
        rows = []
        for r in (lines.values('kind', 'section', 'rate').order_by('section', 'kind', 'rate')
                  .annotate(taxable=Sum('taxable_value'), cgst=Sum('cgst'), sgst=Sum('sgst'), igst=Sum('igst'))):
            rows.append({'kind': KIND_NAMES.get(r['kind'], r['kind']), 'section': r['section'], 'rate': str(r['rate'].normalize()),
                         'taxable': str(r['taxable']), 'cgst': str(r['cgst']), 'sgst': str(r['sgst']), 'igst': str(r['igst']),
                         'tax': str(r['cgst'] + r['sgst'] + r['igst'])})
        def total(section):
            s = lines.filter(section=section).aggregate(c=Sum('cgst'), s=Sum('sgst'), i=Sum('igst'))
            return sum((v or D0) for v in s.values())
        ninefive, forward = total('9(5)'), total('forward')
        ji = JournalLine.objects.filter(account__code='1400', entry__date__gte=start, entry__date__lt=end).aggregate(d=Sum('debit'), c=Sum('credit'))
        input_credit = (ji['d'] or D0) - (ji['c'] or D0)
        period = TaxPeriod.objects.filter(month=start.strftime('%Y-%m')).first()
        return Response({'month': start.strftime('%Y-%m'), 'rows': rows,
                         'section_9_5': str(ninefive), 'forward_charge': str(forward), 'input_credit': str(input_credit),
                         # ITC is never used against 9(5) tax (document 8.2)
                         'payable_9_5': str(ninefive), 'payable_forward': str(max(forward - input_credit, D0)),
                         'credit_carried': str(max(input_credit - forward, D0)),
                         'locked': bool(period and period.locked), 'locked_by': period.locked_by if period else '',
                         'credit_notes': lines.filter(is_credit_note=True).count(), 'orders': lines.values('order').distinct().count()})


class TaxPeriodView(AdminView):
    """Lock a month once its GST is filed (Super Admin). Later entries go to the next open month."""
    permission_classes = [CompanyBooks]

    def post(self, request):
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only a Super Admin can lock or open a month.'}, status=403)
        start, _ = month_range(request.data.get('month'))
        lock = bool(request.data.get('locked'))
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        p, _ = TaxPeriod.objects.get_or_create(month=start.strftime('%Y-%m'))
        p.locked, p.locked_by, p.locked_at = lock, getattr(request.user, 'email', ''), timezone.now()
        p.save()
        audit(request, 'tax_period_lock' if lock else 'tax_period_open', entity='tax_period', entity_id=p.month, reason=reason)
        return Response({'ok': True, 'month': p.month, 'locked': p.locked})


# ── Phase 3: Razorpay and bank reconciliation (1 Jan 2027) ──────────────────
class GatewayReconView(AdminView):
    permission_classes = [CompanyBooks]

    def get(self, request):
        from django.conf import settings as dj
        from ledger.models import BankRow
        from ledger.recon import gateway_summary
        start, end = month_range(request.query_params.get('month'))
        bank = BankRow.objects.filter(date__gte=start, date__lt=end)
        return Response({'month': start.strftime('%Y-%m'), 'settlement_cycle': getattr(dj, 'SETTLEMENT_CYCLE', 'T+1'),
                         'gateway': gateway_summary(start, end),
                         'bank': {'rows': bank.count(), 'matched': bank.exclude(matched_to='').count(),
                                  'unmatched': [{'date': b.date.isoformat(), 'description': b.description, 'reference': b.reference,
                                                 'debit': str(b.debit), 'credit': str(b.credit)} for b in bank.filter(matched_to='')[:200]]}})

    def post(self, request):
        """Upload a CSV: kind=gateway (Razorpay settlement report) or kind=bank (bank statement)."""
        if not request.user.can('finance.manage'):
            return Response({'error': 'Only Finance can upload reconciliation files.'}, status=403)
        f = request.FILES.get('file')
        kind = request.data.get('kind')
        if not f or kind not in ('gateway', 'bank'):
            return Response({'error': 'Choose the file and whether it is the Razorpay report or the bank statement.'}, status=400)
        if f.size > 10 * 1024 * 1024:
            return Response({'error': 'The file is too big (10 MB at most).'}, status=400)
        try:
            text = f.read().decode('utf-8-sig')
        except UnicodeDecodeError:
            return Response({'error': 'Please upload a CSV file (save Excel as CSV).'}, status=400)
        from ledger import recon
        result = recon.import_gateway(text, by=getattr(request.user, 'email', '')) if kind == 'gateway' else recon.import_bank(text)
        audit(request, f'recon_upload_{kind}', entity='reconciliation', entity_id=f.name[:60], after=result)
        return Response({'ok': True, **result})


# ── Phase 4: discounts, offers budgets and expenses (1 Jan 2027) ────────────
class DiscountReportView(AdminView):
    """Who paid for every discount, by coupon or offer (document 7 and reports 7-9), and UNIVERIN offer budgets."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        from billing.models import OrderPricingBreakdown
        from offers.models import UniverinOffer
        start, end = month_range(request.query_params.get('month'))
        by = {}
        for b in (OrderPricingBreakdown.objects.filter(order__created_at__date__gte=start, order__created_at__date__lt=end)
                  .exclude(order__status__in=('cancelled', 'rejected')).filter(Q(univerin_discount__gt=0) | Q(restaurant_discount__gt=0))
                  .only('univerin_discount', 'restaurant_discount', 'detail')):
            c = (b.detail or {}).get('coupon') or {}
            key = c.get('code') or 'No code'
            row = by.setdefault(key, {'code': key, 'name': c.get('name') or '', 'uses': 0, 'univerin': D0, 'restaurant': D0})
            row['uses'] += 1
            row['univerin'] += b.univerin_discount
            row['restaurant'] += b.restaurant_discount
        rows = sorted(by.values(), key=lambda r: -(r['univerin'] + r['restaurant']))
        offers = []
        for o in UniverinOffer.objects.order_by('-starts_at')[:50]:
            spent = (OrderPricingBreakdown.objects.filter(detail__coupon__code=o.code)
                     .exclude(order__status__in=('cancelled', 'rejected')).aggregate(s=Sum('univerin_discount'))['s'] or D0)
            offers.append({'code': o.code, 'name': o.name, 'status': o.status, 'budget': str(o.budget), 'spent': str(spent),
                           'left': str(max(o.budget - spent, D0)), 'approved_by': o.decided_by or o.created_by,
                           'starts': o.starts_at.date().isoformat(), 'ends': o.ends_at.date().isoformat()})
        return Response({'month': start.strftime('%Y-%m'),
                         'rows': [{**r, 'univerin': str(r['univerin']), 'restaurant': str(r['restaurant'])} for r in rows],
                         'total_univerin': str(sum((r['univerin'] for r in rows), D0)),
                         'total_restaurant': str(sum((r['restaurant'] for r in rows), D0)), 'offers': offers})


def expense_json(e, me):
    return {'id': e.id, 'date': e.date.isoformat(), 'category': e.category, 'category_name': e.get_category_display(),
            'payee': e.payee, 'payee_gstin': e.payee_gstin, 'description': e.description, 'amount': str(e.amount),
            'gst': str(e.gst), 'itc_eligible': e.itc_eligible, 'town': e.town, 'payment_method': e.payment_method,
            'status': e.status, 'created_by': e.created_by, 'decided_by': e.decided_by, 'decision_note': e.decision_note,
            'paid_reference': e.paid_reference, 'bill': e.bill_photo.url if e.bill_photo else None,
            'can_decide': e.status == 'waiting' and e.created_by != getattr(me, 'email', '') and me.can('finance.manage'),
            'can_pay': e.status == 'approved' and me.can('finance.manage')}


class ExpensesView(AdminView):
    permission_classes = [CompanyBooks]

    def get(self, request):
        from ledger.models import Expense
        start, end = month_range(request.query_params.get('month'))
        qs = Expense.objects.filter(date__gte=start, date__lt=end)
        tot = qs.exclude(status='rejected').aggregate(a=Sum('amount'), g=Sum('gst'))
        by_cat = {}
        for e in qs.exclude(status='rejected'):
            by_cat[e.get_category_display()] = by_cat.get(e.get_category_display(), D0) + e.amount + e.gst
        return Response({'month': start.strftime('%Y-%m'), 'expenses': [expense_json(e, request.user) for e in qs[:300]],
                         'total': str((tot['a'] or D0) + (tot['g'] or D0)),
                         'by_category': [{'category': k, 'amount': str(v)} for k, v in sorted(by_cat.items(), key=lambda x: -x[1])],
                         'categories': [[k, n] for k, n, _ in Expense.CATEGORIES], 'can_add': request.user.can('finance.manage')})

    def post(self, request):
        from ledger.models import Expense
        if not request.user.can('finance.manage'):
            return Response({'error': 'Only Finance can add expenses.'}, status=403)
        d = request.data
        try:
            amount = Decimal(str(d.get('amount'))).quantize(Decimal('0.01'))
            gst = Decimal(str(d.get('gst') or '0')).quantize(Decimal('0.01'))
            when = date.fromisoformat(d.get('date'))
        except Exception:  # noqa: BLE001
            return Response({'error': 'Please check the date and amounts.'}, status=400)
        if amount <= 0 or gst < 0:
            return Response({'error': 'Amount must be more than 0.'}, status=400)
        cats = {k for k, _, _ in Expense.CATEGORIES}
        if d.get('category') not in cats or not (d.get('payee') or '').strip() or not (d.get('description') or '').strip():
            return Response({'error': 'Category, paid to and description are needed.'}, status=400)
        e = Expense.objects.create(date=when, category=d['category'], payee=d['payee'].strip()[:200],
                                   payee_gstin=(d.get('payee_gstin') or '').strip().upper()[:15], description=d['description'].strip()[:300],
                                   amount=amount, gst=gst, itc_eligible=str(d.get('itc_eligible')).lower() in ('true', '1', 'on'),
                                   payment_method=(d.get('payment_method') or 'bank')[:20], town=(d.get('town') or '')[:100],
                                   bill_photo=request.FILES.get('bill'), created_by=getattr(request.user, 'email', ''))
        audit(request, 'expense_add', entity='expense', entity_id=e.id, after={'payee': e.payee, 'amount': str(e.amount + e.gst)})
        return Response({'ok': True, 'expense': expense_json(e, request.user)}, status=201)


class ExpenseActionView(AdminView):
    permission_classes = [CompanyBooks]

    def post(self, request, expense_id, action):
        from django.db import transaction
        from ledger.engine import post_expense_paid
        from ledger.models import Expense
        if not request.user.can('finance.manage'):
            return Response({'error': 'Only Finance can do this.'}, status=403)
        note = (request.data.get('note') or '').strip()
        with transaction.atomic():
            e = Expense.objects.select_for_update().filter(id=expense_id).first()
            if not e:
                return Response({'error': 'Not found'}, status=404)
            me = getattr(request.user, 'email', '')
            if action in ('approve', 'reject'):
                if e.status != 'waiting':
                    return Response({'error': 'Already decided.'}, status=400)
                if e.created_by == me:
                    return Response({'error': 'Another admin must approve an expense you added.'}, status=403)
                if action == 'reject' and len(note) < 5:
                    return Response({'error': 'Please write why (at least 5 characters).'}, status=400)
                e.status, e.decided_by, e.decision_note = ('approved' if action == 'approve' else 'rejected'), me, note[:300]
            elif action == 'paid':
                if e.status != 'approved':
                    return Response({'error': 'Only an approved expense can be marked paid.'}, status=400)
                if len(note) < 4:
                    return Response({'error': 'Enter the payment reference (UTR, UPI or receipt number).'}, status=400)
                e.status, e.paid_reference = 'paid', note[:100]
            else:
                return Response({'error': 'Unknown action'}, status=400)
            e.save()
            if e.status == 'paid':
                post_expense_paid(e)          # always in the books, whatever the ledger switch says
            audit(request, f'expense_{action}', entity='expense', entity_id=e.id, reason=note, after={'status': e.status})
        return Response({'ok': True, 'expense': expense_json(e, request.user)})


# ── Phase 5: P&L, balance sheet, cash flow, finance dashboard (1 Jan 2027) ───
ORDER_COSTS = ('5100', '5110', '5120', '5200', '5300', '5310', '5440')      # costs that come with orders
SOURCE_NAMES = {'gateway': 'Razorpay settlements', 'settlement': 'Payouts to restaurants and riders',
                'expense': 'Business expenses', 'refund': 'Refunds paid', 'order': 'Orders', 'reversal': 'Corrections',
                'manual': 'Manual entries'}


def period(request):
    today = date.today()
    start = day(request.query_params.get('from'), today.replace(day=1))
    end = day(request.query_params.get('to'), today)
    return start, end


def sums(lines):
    """code -> (debit, credit)."""
    return {r['account__code']: (r['d'] or D0, r['c'] or D0)
            for r in lines.values('account__code').annotate(d=Sum('debit'), c=Sum('credit'))}


def csv_response(name, header, rows):
    out = StringIO()
    w = csv.writer(out)
    w.writerow(header)
    w.writerows(rows)
    resp = HttpResponse(out.getvalue(), content_type='text/csv')
    resp['Content-Disposition'] = f'attachment; filename="{name}.csv"'
    return resp


def pnl(lines, policy='agent'):
    s = sums(lines)
    names = dict(Account.objects.values_list('code', 'name'))
    kinds = dict(Account.objects.values_list('code', 'kind'))
    revenue = [(c, names[c], s[c][1] - s[c][0]) for c in sorted(s) if kinds.get(c) == 'revenue']
    costs = [(c, names[c], s[c][0] - s[c][1]) for c in sorted(s) if kinds.get(c) == 'expense' and c in ORDER_COSTS]
    opex = [(c, names[c], s[c][0] - s[c][1]) for c in sorted(s) if kinds.get(c) == 'expense' and c not in ORDER_COSTS]
    gross = []
    if policy == 'principal':
        # Principal view (accounting policy setting): food shown gross, the restaurant's share as a cost.
        food = lines.filter(account__code='2100', entry__source='order').aggregate(c=Sum('credit'))['c'] or D0
        gross = [('food', 'Food sales passed to restaurants', food)]
    total_rev = sum((r[2] for r in revenue), D0) + sum((g[2] for g in gross), D0)
    total_costs = sum((r[2] for r in costs), D0) + sum((g[2] for g in gross), D0)
    contribution = total_rev - total_costs
    total_opex = sum((r[2] for r in opex), D0)
    j = lambda rows: [{'code': c, 'name': n, 'amount': str(a)} for c, n, a in rows if a]
    return {'policy': policy, 'revenue': j(gross + revenue), 'order_costs': j(gross + costs), 'operating_expenses': j(opex),
            'total_revenue': str(total_rev), 'total_order_costs': str(total_costs), 'contribution': str(contribution),
            'total_operating_expenses': str(total_opex), 'operating_result': str(contribution - total_opex)}


class PnlView(AdminView):
    """Profit and loss for a period, for all towns or one, and town by town (document 15 and 16)."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        from django.conf import settings as dj
        start, end = period(request)
        policy = getattr(dj, 'ACCOUNTING_POLICY', 'agent')
        lines = JournalLine.objects.filter(entry__date__gte=start, entry__date__lte=end)
        town = request.query_params.get('town') or ''
        if town:
            lines = lines.filter(entry__town__iexact=town)
        data = pnl(lines, policy)
        towns = []
        for t in sorted(set(JournalLine.objects.filter(entry__date__gte=start, entry__date__lte=end).values_list('entry__town', flat=True))):
            p = pnl(JournalLine.objects.filter(entry__date__gte=start, entry__date__lte=end, entry__town=t), policy)
            towns.append({'town': t or 'Company (no town)', 'revenue': p['total_revenue'], 'order_costs': p['total_order_costs'],
                          'contribution': p['contribution'], 'operating_expenses': p['total_operating_expenses'],
                          'result': p['operating_result']})
        if request.query_params.get('export') == 'csv':
            rows = [['Revenue', r['name'], r['amount']] for r in data['revenue']] + \
                   [['Order costs', r['name'], r['amount']] for r in data['order_costs']] + \
                   [['Contribution', '', data['contribution']]] + \
                   [['Operating expenses', r['name'], r['amount']] for r in data['operating_expenses']] + \
                   [['Operating result', '', data['operating_result']]] + [[]] + \
                   [['Town', t['town'], t['result']] for t in towns]
            return csv_response(f'UNIVERIN P&L {start} to {end}', ['Section', 'Line', 'Amount (Rs)'], rows)
        return Response({'from': start.isoformat(), 'to': end.isoformat(), 'town': town, **data, 'towns': towns})


class BalanceSheetView(AdminView):
    permission_classes = [CompanyBooks]

    def get(self, request):
        to = day(request.query_params.get('to'), date.today())
        lines = JournalLine.objects.filter(entry__date__lte=to)
        s = sums(lines)
        accounts = Account.objects.order_by('code')
        part = lambda kind, sign: [{'code': a.code, 'name': a.name,
                                    'amount': str(sign * (s[a.code][0] - s[a.code][1]))}
                                   for a in accounts if a.kind == kind and a.code in s and s[a.code][0] != s[a.code][1]]
        assets, liabilities, equity = part('asset', 1), part('liability', -1), part('equity', -1)
        result = Decimal(pnl(lines)['operating_result'])
        ta = sum((Decimal(r['amount']) for r in assets), D0)
        tl = sum((Decimal(r['amount']) for r in liabilities), D0)
        te = sum((Decimal(r['amount']) for r in equity), D0) + result
        return Response({'to': to.isoformat(), 'assets': assets, 'liabilities': liabilities, 'equity': equity,
                         'result_to_date': str(result), 'total_assets': str(ta), 'total_liabilities': str(tl),
                         'total_equity': str(te), 'balanced': ta == tl + te})


class CashFlowView(AdminView):
    """Money in and out of the bank accounts, by what caused it."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        start, end = period(request)
        bank = JournalLine.objects.filter(account__code__in=('1100', '1110'))
        opening = bank.filter(entry__date__lt=start).aggregate(d=Sum('debit'), c=Sum('credit'))
        opening = (opening['d'] or D0) - (opening['c'] or D0)
        rows = []
        for r in (bank.filter(entry__date__gte=start, entry__date__lte=end).values('entry__source')
                  .annotate(d=Sum('debit'), c=Sum('credit')).order_by('entry__source')):
            rows.append({'source': SOURCE_NAMES.get(r['entry__source'], r['entry__source']),
                         'in': str(r['d'] or D0), 'out': str(r['c'] or D0), 'net': str((r['d'] or D0) - (r['c'] or D0))})
        net = sum((Decimal(r['net']) for r in rows), D0)
        return Response({'from': start.isoformat(), 'to': end.isoformat(), 'opening': str(opening), 'rows': rows,
                         'net': str(net), 'closing': str(opening + net)})


class FinanceDashboardView(AdminView):
    """Document 15: daily (or any period) performance, plus restaurant-wise and rider-wise lines."""
    permission_classes = [CompanyBooks]

    def get(self, request):
        from orders.models import Order
        start, end = period(request)
        orders = Order.objects.filter(created_at__date__gte=start, created_at__date__lte=end)
        lines = JournalLine.objects.filter(entry__date__gte=start, entry__date__lte=end)
        s = sums(lines)
        dr = lambda c: (s.get(c, (D0, D0))[0] - s.get(c, (D0, D0))[1])
        cr = lambda c: -dr(c)
        p = pnl(lines)
        cards = {
            'orders': orders.count(), 'completed': orders.filter(status='delivered').count(),
            'cancelled': orders.filter(status__in=('cancelled', 'rejected')).count(),
            'customer_collections': str(lines.filter(entry__source='order', account__code__in=('1200', '1210'))
                                        .aggregate(d=Sum('debit'))['d'] or D0),
            'food_sales_to_restaurants': str(lines.filter(entry__source='order', account__code='2100').aggregate(c=Sum('credit'))['c'] or D0),
            'univerin_markup_and_commission': str(cr('4100')), 'rider_allocation': str(dr('5100')),
            'rider_pay_total': str(lines.filter(entry__source='order', account__code='2200').aggregate(c=Sum('credit'))['c'] or D0),
            'delivery_subsidies': str(dr('5110')), 'discounts_univerin': str(dr('5200')),
            'gateway_charges': str(dr('5300') + dr('5310')),
            'gst_payable': str(cr('2400') + cr('2410') + cr('2420')), 'net_contribution': p['contribution'],
            'operating_result': p['operating_result'],
        }
        restaurants = []
        for r in (lines.filter(account__code='2100', party_type='restaurant', entry__source='order').values('party_id')
                  .annotate(n=Sum('credit')).order_by('-n')[:50]):
            from vendors.models import Vendor
            v = Vendor.objects.filter(id=r['party_id']).only('shop_name', 'town').first()
            count = lines.filter(account__code='2100', party_type='restaurant', party_id=r['party_id'], entry__source='order').count()
            restaurants.append({'name': v.shop_name if v else r['party_id'], 'town': v.town if v else '', 'orders': count,
                                'payable': str(r['n']), 'average': str((r['n'] / count).quantize(P)) if count else '0'})
        riders = []
        for r in (lines.filter(account__code='2200', party_type='rider').values('party_id')
                  .annotate(n=Sum('credit')).order_by('-n')[:50]):
            from users.models import User
            u = User.objects.filter(id=r['party_id']).only('full_name').first()
            mine = lines.filter(party_type='rider', party_id=r['party_id'])
            riders.append({'name': u.full_name if u else r['party_id'],
                           'deliveries': mine.filter(account__code='2200', entry__source='order').values('entry').distinct().count(),
                           'allocation': str(mine.filter(account__code='5100').aggregate(d=Sum('debit'))['d'] or D0),
                           'subsidy': str(mine.filter(account__code='5110').aggregate(d=Sum('debit'))['d'] or D0),
                           'incentives': str(mine.filter(account__code='5120').aggregate(d=Sum('debit'))['d'] or D0),
                           'total': str(r['n'])})
        return Response({'from': start.isoformat(), 'to': end.isoformat(), 'cards': cards,
                         'restaurants': restaurants, 'riders': riders})
