"""The central posting engine (finance document sections 9, 10 and 19).

post_order(order): one balanced entry when an order is delivered, from the price breakdown saved
with the order (never recalculated). post_settlement_paid(line): when a payout is confirmed.
reverse(entry): a correction. Every call is idempotent: the same ref is posted once only.
"""
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Account, JournalEntry, JournalLine

D0 = Decimal('0.00')
P = Decimal('0.01')


def enabled():
    return getattr(settings, 'LEDGER_ENABLED', False)


class Builder:
    def __init__(self):
        self.lines = []

    def dr(self, code, amount, **kw):
        self._add(code, Decimal(amount), D0, **kw)

    def cr(self, code, amount, **kw):
        self._add(code, D0, Decimal(amount), **kw)

    def _add(self, code, debit, credit, memo='', party=('', ''), detail=None):
        debit, credit = debit.quantize(P), credit.quantize(P)
        if debit < 0:                       # a negative amount goes to the other side
            debit, credit = D0, credit - debit
        if credit < 0:
            debit, credit = debit - credit, D0
        if debit == 0 and credit == 0:
            return
        self.lines.append((code, debit, credit, memo, party, detail or {}))

    def totals(self):
        return sum(l[1] for l in self.lines), sum(l[2] for l in self.lines)

    def save(self, ref, date, source, description, order=None, town='', reversal_of=None, rules_version=''):
        dr, cr = self.totals()
        if dr != cr:
            raise ValueError(f'Entry {ref} does not balance: debit {dr}, credit {cr}')
        if not self.lines:
            return None
        from .chart import ensure_chart
        ensure_chart()
        accounts = {a.code: a for a in Account.objects.all()}
        try:
            with transaction.atomic():
                e = JournalEntry.objects.create(ref=ref, date=date, source=source, description=description[:300],
                                                order=order, town=town or '', reversal_of=reversal_of,
                                                rules_version=rules_version or '')
                JournalLine.objects.bulk_create([
                    JournalLine(entry=e, account=accounts[code], debit=d, credit=c, memo=memo[:200],
                                party_type=party[0], party_id=str(party[1] or ''), detail=detail)
                    for code, d, c, memo, party, detail in self.lines])
        except IntegrityError:
            return JournalEntry.objects.filter(ref=ref).first()      # already posted: never twice
        return e


def _m(v):
    return Decimal(str(v or 0)).quantize(P)


def post_order(order):
    """Post a delivered order once. Orders without a saved price breakdown (old billing) are skipped."""
    ref = f'order:{order.pk}:delivered'
    if JournalEntry.objects.filter(ref=ref).exists():
        return JournalEntry.objects.get(ref=ref)
    b = getattr(order, 'pricing_breakdown', None) if hasattr(order, 'pricing_breakdown') else None
    if b is None or order.status != 'delivered':
        return None
    d = b.detail or {}
    model_a = b.pricing_model == 'A'
    share = b.delivery_allocation if model_a else b.delivery_contribution
    fee = b.customer_delivery_fee
    partner = b.partner_compensation
    support = partner - share - fee                 # + UNIVERIN pays the rider; - UNIVERIN keeps part of the fee
    round_off = _m(d.get('round_off'))
    tds = b.restaurant_tds
    restaurant = ('restaurant', order.vendor_id)
    rider = ('rider', order.delivery_partner_id)
    cod = order.payment_mode == 'cod'
    x = Builder()
    info = {'food_value': str(b.seller_food_value - b.restaurant_discount if model_a else b.food_taxable_value),
            'distance_km': str(b.distance_km), 'rider_share': str(share), 'rider_target': d.get('rider_target'),
            'customer_delivery_fee': str(fee), 'subsidy': str(max(support, D0)), 'model': b.pricing_model}
    # What the customer paid
    x.dr('1210' if cod else '1200', b.customer_total, memo='Customer payment' + (' (cash with rider)' if cod else ''),
         party=rider if cod else ('buyer', order.buyer_id))
    x.dr('5200', b.univerin_discount, memo='UNIVERIN-funded discount')
    if model_a:
        x.dr('5100', share, memo='Rider food allocation (from UNIVERIN margin)', party=rider)
    if support > 0:
        x.dr('5110', support, memo='Rider delivery subsidy (UNIVERIN)', party=rider)
    # What is owed to others
    x.cr('2100', b.restaurant_settlement, memo='Restaurant menu entitlement', party=restaurant)
    x.cr('2200', partner, memo='Delivery partner pay', party=rider, detail=info)
    x.cr('2400', b.restaurant_gst, memo='GST on restaurant service (9(5))')
    x.cr('2410', b.delivery_gst, memo='GST on delivery service')
    x.cr('2420', b.platform_gst + b.commission_gst + b.margin_gst, memo='GST on UNIVERIN services')
    x.cr('2900', tds, memo='TDS held from restaurant', party=restaurant)
    x.cr('4110', b.platform_fee, memo='Platform fee')
    if support < 0:
        x.cr('4300', -support, memo='Delivery fee kept by UNIVERIN')
    x.cr('4900', round_off, memo='Whole-rupee round off')
    dr, cr = x.totals()
    x.cr('4100', dr - cr, memo='Commission' if not model_a else 'Markup margin')
    # Incentives already recorded for this delivery
    earning = getattr(order, 'partner_earning', None) if hasattr(order, 'partner_earning') else None
    if earning is not None and earning.incentive:
        x.dr('5120', earning.incentive, memo='Rider incentive', party=rider)
        x.cr('2200', earning.incentive, memo='Rider incentive', party=rider)
    # Razorpay charge, estimated from Pricing settings until reconciled (Phase 3)
    if not cod:
        from billing.config import settings_values
        s = settings_values()
        charge = (b.customer_total * Decimal(s.gateway_rate) / 100).quantize(P)
        gst = (charge * Decimal(s.gateway_gst_rate) / 100).quantize(P)
        x.dr('5300', charge, memo='Razorpay charge (estimate)')
        x.dr('1400', gst, memo='GST on Razorpay charge (estimate)')
        x.cr('1200', charge + gst, memo='Razorpay charge (estimate)')
    when = timezone.localdate(order.delivered_at or timezone.now())
    return x.save(ref, when, 'order', f'Order {order.order_number} delivered', order=order,
                  town=order.vendor.town or '', rules_version=b.rules_version)


def post_settlement_paid(line):
    """A payout confirmed with its bank reference: the payable goes down, the bank goes down."""
    ref = f'settlement_line:{line.pk}:paid'
    amount = _m(line.amount)
    x = Builder()
    if line.vendor_id:
        x.dr('2100', amount, memo=f'Paid, UTR {line.payment_ref}', party=('restaurant', line.vendor_id))
    else:
        x.dr('2200', amount, memo=f'Paid, UTR {line.payment_ref}', party=('rider', line.partner_id))
    x.cr('1110', amount, memo=f'Bank transfer {line.payment_ref}')
    return x.save(ref, timezone.localdate(line.paid_at or timezone.now()), 'settlement',
                  f'Payout to {line.payee_name}', town=line.town)


def reverse(entry, reason):
    """Correction: the same lines with debit and credit swapped, pointing to the original."""
    x = Builder()
    for l in entry.lines.select_related('account'):
        x._add(l.account.code, l.credit, l.debit, memo=f'Reversal: {l.memo}'[:200], party=(l.party_type, l.party_id), detail=l.detail)
    return x.save(f'reversal:{entry.pk}', timezone.localdate(), 'reversal', f'Reversal of {entry.ref}: {reason}',
                  order=entry.order, town=entry.town, reversal_of=entry)


def safe(fn, *args):
    """Never let the ledger block a delivery or a payout."""
    if not enabled():
        return None
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('Ledger posting failed')
        return None
