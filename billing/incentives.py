"""Partner pay per delivery: base pay plus peak / rain incentives."""
import logging
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)
ZERO = Decimal('0.00')


def rule_applies(rule, town, at):
    if not rule.is_active:
        return False
    if rule.town and rule.town.strip().lower() != (town or '').strip().lower():
        return False
    if rule.starts_at and at < rule.starts_at:
        return False
    if rule.ends_at and at >= rule.ends_at:
        return False
    local = timezone.localtime(at)
    if rule.days and local.weekday() not in rule.days:
        return False
    if rule.start_time and rule.end_time:
        t = local.time()
        if rule.start_time <= rule.end_time:
            if not (rule.start_time <= t < rule.end_time):
                return False
        elif not (t >= rule.start_time or t < rule.end_time):  # e.g. 22:00–01:00
            return False
    return True


def incentives_for(town, at=None):
    """[{kind, rule_id, name, amount}] that apply to a delivery in `town` at `at`."""
    from django.conf import settings
    from .models import IncentiveRule
    if getattr(settings, 'RIDER_PAY_FOOD_SHARE_ONLY', False):
        return []                            # founder, 30 Dec 2026: no peak, rain or festival bonus
    at = at or timezone.now()
    best = {}
    for rule in IncentiveRule.objects.filter(is_active=True):
        if not rule_applies(rule, town, at):
            continue
        key = rule.kind
        cur = best.get(key)
        # A town's own rule wins over an all-towns rule; then the highest amount.
        rank = (1 if rule.town else 0, rule.amount)
        if cur is None or rank > cur[0]:
            best[key] = (rank, rule)
    return [{'kind': r.kind, 'rule_id': r.id, 'name': r.name, 'amount': str(r.amount)}
            for _, r in sorted(best.values(), key=lambda x: x[1].kind)]


def base_pay(order):
    """Billing v2 orders pay the partner fee + restaurant contribution; older orders pay the delivery fee."""
    breakdown = getattr(order, 'pricing_breakdown', None)
    try:
        if breakdown is not None:
            return breakdown.partner_compensation
    except Exception:
        pass
    return Decimal(order.delivery_fee or 0)


def record_delivery_earning(order_id):
    """Save the partner's pay for a delivered order once (safe to call again)."""
    from orders.models import Order
    from .models import PartnerEarning
    order = Order.objects.select_related('vendor', 'delivery_partner').filter(id=order_id).first()
    if not order or order.dp_status != 'delivered' or not order.delivery_partner_id:
        return None
    existing = PartnerEarning.objects.filter(order=order).first()
    if existing:
        return existing
    town = (order.vendor.town if order.vendor_id else '') or ''
    at = timezone.now()
    detail = incentives_for(town, at)
    incentive = sum((Decimal(d['amount']) for d in detail), ZERO)
    pay = Decimal(base_pay(order)).quantize(Decimal('0.01'))
    try:
        with transaction.atomic():
            return PartnerEarning.objects.create(
                order=order, partner_id=order.delivery_partner_id, town=town,
                base_pay=pay, incentive=incentive, incentive_detail=detail,
                total=pay + incentive, delivered_at=at)
    except IntegrityError:
        return PartnerEarning.objects.filter(order=order).first()
