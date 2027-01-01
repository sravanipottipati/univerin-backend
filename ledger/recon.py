"""Phase 3 (finance document 11 and 12): Razorpay and bank reconciliation.

Upload Razorpay's settlement report and the bank statement as CSV files. Each row is saved once.
Payments are matched to orders; the real Razorpay fee replaces the estimate in the ledger, and each
settlement moves money from "gateway receivable" to the settlement bank account. Bank lines are
matched by UTR to Razorpay settlements, payouts to restaurants and riders, and refunds.
"""
import csv
import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import StringIO

from django.db.models import Sum

from .engine import Builder, D0, P
from .models import BankRow, GatewayRow, JournalEntry, JournalLine


def _dec(v):
    try:
        return Decimal(str(v or '0').replace(',', '').replace('₹', '').strip() or '0').quantize(P)
    except InvalidOperation:
        return D0


def _day(v):
    v = (v or '').strip()
    for text in (v, v[:19], v[:10]):
        for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d/%m/%y', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S',
                    '%d/%m/%Y %H:%M:%S', '%d-%b-%Y', '%d %b %Y', '%d-%b-%y'):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return None


def _rows(text):
    reader = csv.DictReader(StringIO(text))
    for r in reader:
        yield {(k or '').strip().lower().replace(' ', '_'): (v or '').strip() for k, v in r.items()}


def orders_for_payment(pid):
    from orders.models import MultiShopCheckout, Order
    found = list(Order.objects.filter(razorpay_payment_id=pid).select_related('pricing_breakdown'))
    if not found:
        mc = MultiShopCheckout.objects.filter(razorpay_payment_id=pid).first()
        if mc:
            found = list(Order.objects.filter(multi_checkout=mc).select_related('pricing_breakdown'))
    return found


def import_gateway(text, by=''):
    """Returns counts. Safe to upload the same file again."""
    added = skipped = matched = 0
    for r in _rows(text):
        eid = r.get('entity_id') or r.get('payment_id') or r.get('id') or ''
        if not eid:
            continue
        kind = (r.get('type') or ('refund' if eid.startswith('rfnd_') else 'payment')).lower()
        key = f'{eid}:{kind}'
        if GatewayRow.objects.filter(key=key).exists():
            skipped += 1
            continue
        amount = _dec(r.get('amount') or r.get('credit') or r.get('debit'))
        row = GatewayRow(key=key, entity_id=eid, kind=kind, amount=amount, fee=_dec(r.get('fee')), tax=_dec(r.get('tax')),
                         settlement_id=r.get('settlement_id', ''), utr=r.get('settlement_utr') or r.get('utr', ''),
                         settled_at=_day(r.get('settled_at') or r.get('settlement_date')), uploaded_by=by)
        orders = orders_for_payment(eid) if kind == 'payment' else []
        row.orders = [o.order_number for o in orders]
        row.matched = bool(orders)
        row.save()
        added += 1
        if orders:
            matched += 1
            post_fee_difference(row, orders)
    for sid in set(GatewayRow.objects.exclude(settlement_id='').values_list('settlement_id', flat=True)):
        post_settlement(sid)
    return {'added': added, 'already_there': skipped, 'matched': matched}


def post_fee_difference(row, orders):
    """The real Razorpay fee and its GST replace the estimate posted with the order."""
    est = JournalLine.objects.filter(entry__order__in=orders, entry__source='order')
    est_fee = est.filter(account__code='5300').aggregate(s=Sum('debit'))['s'] or D0
    est_tax = est.filter(account__code='1400').aggregate(s=Sum('debit'))['s'] or D0
    x = Builder()
    x.dr('5300', row.fee - est_fee, memo=f'Razorpay fee, actual vs estimate ({row.entity_id})')
    x.dr('1400', row.tax - est_tax, memo=f'Razorpay GST, actual vs estimate ({row.entity_id})')
    dr, cr = x.totals()
    x.cr('1200', dr - cr, memo=f'Razorpay fee correction ({row.entity_id})')
    x.save(f'gateway_fee:{row.entity_id}', row.settled_at or date.today(), 'gateway', f'Razorpay fee for {row.entity_id}')


def post_settlement(settlement_id):
    rows = GatewayRow.objects.filter(settlement_id=settlement_id)
    net = D0
    for r in rows:
        sign = Decimal('-1') if r.kind == 'refund' else Decimal('1')
        net += sign * r.amount - r.fee - r.tax
    first = rows.first()
    x = Builder()
    x.dr('1110', net, memo=f'Razorpay settlement {settlement_id} (UTR {first.utr})')
    x.cr('1200', net, memo=f'Razorpay settlement {settlement_id}')
    x.save(f'gateway_settlement:{settlement_id}', first.settled_at or date.today(), 'gateway',
           f'Razorpay settlement {settlement_id}')


def import_bank(text):
    added = skipped = 0
    for r in _rows(text):
        day = _day(r.get('date') or r.get('txn_date') or r.get('transaction_date') or r.get('value_date'))
        if not day:
            continue
        desc = r.get('description') or r.get('narration') or r.get('particulars') or ''
        ref = r.get('reference') or r.get('utr') or r.get('ref_no') or r.get('chq/ref_no') or r.get('cheque_no') or ''
        debit = _dec(r.get('debit') or r.get('withdrawal') or r.get('withdrawal_amt'))
        credit = _dec(r.get('credit') or r.get('deposit') or r.get('deposit_amt'))
        key = hashlib.sha1(f'{day}|{desc}|{ref}|{debit}|{credit}'.encode()).hexdigest()
        if BankRow.objects.filter(key=key).exists():
            skipped += 1
            continue
        BankRow.objects.create(key=key, date=day, description=desc[:300], reference=ref[:100], debit=debit, credit=credit,
                               matched_to=match_bank(desc, ref, debit, credit))
        added += 1
    return {'added': added, 'already_there': skipped}


def match_bank(desc, ref, debit, credit):
    """What a bank line is: a Razorpay settlement, a payout to a restaurant or rider, or a refund."""
    from billing.models import SettlementLine
    text = f'{desc} {ref}'.upper()
    for utr in set(GatewayRow.objects.exclude(utr='').values_list('utr', flat=True)):
        if utr.upper() in text:
            return f'Razorpay settlement UTR {utr}'
    for line in SettlementLine.objects.filter(status='paid').exclude(payment_ref='').only('payment_ref', 'payee_name', 'amount'):
        if line.payment_ref.upper() in text and abs(line.amount - debit) < Decimal('1'):
            return f'Payout to {line.payee_name} ({line.payment_ref})'
    return ''


def gateway_summary(start, end):
    from orders.models import Order
    rows = GatewayRow.objects.filter(uploaded_at__date__gte=start) if start else GatewayRow.objects.all()
    paid_online = Order.objects.filter(payment_mode='online', payment_status='paid', created_at__date__gte=start,
                                       created_at__date__lt=end).exclude(razorpay_payment_id__isnull=True).exclude(razorpay_payment_id='')
    seen = set(GatewayRow.objects.values_list('entity_id', flat=True))
    missing = [o.order_number for o in paid_online if o.razorpay_payment_id not in seen][:200]
    agg = rows.aggregate(a=Sum('amount'), f=Sum('fee'), t=Sum('tax'))
    return {'rows': rows.count(), 'matched': rows.filter(matched=True).count(),
            'unmatched': list(rows.filter(matched=False, kind='payment').values_list('entity_id', flat=True)[:200]),
            'refund_rows': rows.filter(kind='refund').count(),
            'amount': str(agg['a'] or D0), 'fee': str(agg['f'] or D0), 'tax': str(agg['t'] or D0),
            'settlements': JournalEntry.objects.filter(ref__startswith='gateway_settlement:').count(),
            'orders_not_in_report': missing}
