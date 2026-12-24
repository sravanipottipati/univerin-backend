"""What sellers and delivery partners see about their money (founder, 15 Dec 2026).

Every figure comes from order_money(), the same function the settlement run pays
from, so a screen or a download can never disagree with the bank transfer.
"Paid" means the settlement line is marked paid, not that the buyer has paid.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Prefetch
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import PartnerEarning, Settlement, SettlementLine, SettlementOrder

D0 = Decimal('0.00')


def money(v):
    return str(Decimal(v or 0).quantize(Decimal('0.01')))


def with_money(qs, kind=Settlement.KIND_RESTAURANT):
    """Load what is needed below in a few queries."""
    links = SettlementOrder.objects.filter(kind=kind).select_related('line__settlement')
    return (qs.select_related('pricing_breakdown').annotate(done_at=Coalesce('delivered_at', 'updated_at'))
              .prefetch_related(Prefetch('settlement_links', queryset=links, to_attr='money_links')))


def payout_state(order):
    """('paid' | 'on_hold' | 'pending', paid_at)"""
    line = order.money_links[0].line if order.money_links else None
    if line is None:
        return 'pending', None
    return line.status, line.paid_at


def seller_earning(order):
    """The seller's own figures for one order. food - every deduction = you_get."""
    from adminpanel.reports import order_money
    m = order_money(order)
    b = getattr(order, 'pricing_breakdown', None)
    share = D0
    if b is not None and m['model'] == 'A':
        food, commission, gst, tax = b.seller_food_value - b.restaurant_discount, D0, D0, b.restaurant_tds
    elif b is not None:
        food, commission, gst, share, tax = (b.food_taxable_value, b.commission, b.commission_gst,
                                             b.delivery_contribution, b.restaurant_tds)
    else:
        food, commission, tax = m['food'], m['commission'], order.tcs_amount or D0
        gst = food - commission - tax - m['restaurant_payable']
    state, paid_at = payout_state(order)
    return {'model': m['model'], 'food': food, 'commission': commission, 'commission_gst': gst, 'delivery_share': share,
            'tax': tax, 'you_get': m['restaurant_payable'], 'state': state, 'paid_at': paid_at}


def seller_earning_json(order):
    e = seller_earning(order)
    return {**{k: money(e[k]) for k in ('food', 'commission', 'commission_gst', 'delivery_share', 'tax', 'you_get')},
            'model': e['model'], 'state': e['state'], 'paid_at': e['paid_at'] and e['paid_at'].isoformat()}


def period_starts():
    """Calendar days in India: today, the last 7 days, the last 30 days."""
    today = timezone.localdate()
    return {'today': today, 'week': today - timedelta(days=6), 'month': today - timedelta(days=29)}


def seller_summary(vendor):
    from orders.models import Order
    total, paid = D0, D0
    starts = period_starts()
    periods = {k: {'orders': 0, 'food': D0, 'you_get': D0} for k in starts}
    count = 0
    for o in with_money(Order.objects.filter(vendor=vendor, status='delivered')):
        e = seller_earning(o)
        count += 1
        total += e['you_get']
        if e['state'] == 'paid':
            paid += e['you_get']
        day = timezone.localdate(o.done_at)
        for k, start in starts.items():
            if day >= start:
                periods[k]['orders'] += 1
                periods[k]['food'] += e['food']
                periods[k]['you_get'] += e['you_get']
    return {'orders': count, 'total': total, 'paid': paid, 'pending': total - paid,
            'periods': {k: {'orders': p['orders'], 'food': money(p['food']), 'you_get': money(p['you_get']),
                            'deductions': money(p['food'] - p['you_get'])} for k, p in periods.items()}}


def partner_payouts(user, limit=30):
    """Approved settlements for this delivery partner, newest first, with a statement each (24 Dec 2026)."""
    lines = (SettlementLine.objects.filter(partner=user, settlement__status='approved')
             .select_related('settlement').order_by('-settlement__period_to', '-id')[:limit])
    return [{'id': l.id, 'from': l.settlement.period_from.isoformat(), 'to': l.settlement.period_to.isoformat(),
             'orders': l.orders, 'amount': money(l.amount), 'status': l.status,
             'paid_at': l.paid_at and l.paid_at.isoformat(), 'reference': l.payment_ref} for l in lines]


def seller_payouts(vendor, limit=60):
    """Approved settlements for this restaurant, newest first. Drafts are not shown: they can still change."""
    lines = (SettlementLine.objects.filter(vendor=vendor, settlement__status='approved')
             .select_related('settlement').order_by('-settlement__period_to', '-id')[:limit])
    return [{'id': l.id, 'from': l.settlement.period_from.isoformat(), 'to': l.settlement.period_to.isoformat(),
             'orders': l.orders, 'amount': money(l.amount), 'status': l.status,
             'paid_at': l.paid_at and l.paid_at.isoformat(), 'reference': l.payment_ref,
             'created_at': l.settlement.created_at.isoformat()} for l in lines]


def partner_balance(user):
    """Pay not yet settled, and the cash the partner is holding for UNIVERIN."""
    from orders.models import Order
    orders = list(with_money(Order.objects.filter(delivery_partner=user, status='delivered'), Settlement.KIND_PARTNER))
    saved = {e.order_id: e.total for e in PartnerEarning.objects.filter(order__in=[o.pk for o in orders])}
    pay, cash = D0, D0
    for o in orders:
        if payout_state(o)[0] == 'paid':
            continue
        pay += saved.get(o.pk, o.delivery_fee or D0)
        if o.payment_mode == 'cod':
            cash += o.total_amount or D0
    from .session_bonus import unpaid
    bonus = unpaid(user)
    pay += bonus
    return {'unpaid_bonus': money(bonus), 'unpaid_pay': money(pay), 'cash_in_hand': money(cash), 'balance': money(pay - cash)}
