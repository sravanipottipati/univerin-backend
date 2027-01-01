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
