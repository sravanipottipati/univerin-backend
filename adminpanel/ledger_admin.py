"""Admin -> Ledger (Phase 1 Part B, 1 Jan 2027): trial balance, and a running statement for one
restaurant or one delivery partner. Read only: entries are posted by ledger/engine.py."""
from datetime import date
from decimal import Decimal

from django.db.models import Q, Sum
from rest_framework.response import Response

from ledger.models import Account, JournalLine

from .auth import AdminPermission
from .views import AdminView

D0 = Decimal('0.00')


def day(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


class TrialBalanceView(AdminView):
    permission_classes = [AdminPermission.require('finance.view')]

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
    permission_classes = [AdminPermission.require('finance.view')]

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
    permission_classes = [AdminPermission.require('finance.view')]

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
    permission_classes = [AdminPermission.require('finance.view')]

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
    permission_classes = [AdminPermission.require('finance.view')]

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
    permission_classes = [AdminPermission.require('finance.view')]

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
