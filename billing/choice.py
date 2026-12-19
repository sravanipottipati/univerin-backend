"""Billing model per restaurant: Model A (UNIVERIN margin) or Model B (commission).

A change is asked for by the restaurant, approved by an admin, and starts the next
day at midnight (India time). Orders keep the model they were placed with.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

MODELS = ('A', 'B')
NEW_SHOP_MODEL = 'A'          # shops that register from 19 Dec 2026 (founder); older shops keep theirs


def effective_model(vendor, at=None):
    """The model in force now; an approved change whose start has come is saved on the way."""
    at = at or timezone.now()
    nxt, start = getattr(vendor, 'pricing_model_next', ''), getattr(vendor, 'pricing_model_from', None)
    if nxt in MODELS and start and start <= at:
        from vendors.models import Vendor
        Vendor.objects.filter(pk=vendor.pk, pricing_model_next=nxt).update(
            pricing_model=nxt, pricing_model_next='', pricing_model_from=None)
        vendor.pricing_model, vendor.pricing_model_next, vendor.pricing_model_from = nxt, '', None
    return vendor.pricing_model if vendor.pricing_model in MODELS else 'B'


def next_midnight(now=None):
    day = timezone.localdate(now or timezone.now()) + timedelta(days=1)
    return timezone.make_aware(datetime.combine(day, time.min))


def terms_for(vendor):
    """Both models' rates for this restaurant (with any special agreement), plus a ₹180 example."""
    from .commercial import apply_rules
    from .config import active_config, rules_from_config
    from .engine import LineItem, MODEL_A, MODEL_B, calculate
    from dataclasses import replace
    rules, _ = apply_rules(rules_from_config(active_config()), vendor)
    pct = lambda d: f'{Decimal(d).normalize():f}%'
    out = {}
    for m in (MODEL_A, MODEL_B):
        b = calculate([LineItem(Decimal('180'), 1)], Decimal('1'), replace(rules, pricing_model=m))
        out[m] = {
            'example': {'seller_price': '180', 'buyer_sees': str(b.food_value), 'you_get': str(b.restaurant_settlement),
                        'commission': str(b.commission), 'commission_gst': str(b.commission_gst),
                        'delivery_share': str(b.delivery_contribution), 'univerin_margin': str(b.univerin_margin)},
            'rates': ({'margin': pct(rules.margin_rate), 'delivery_from_margin': pct(rules.allocation_rate),
                       'remaining_margin': pct(rules.margin_rate - rules.allocation_rate)} if m == MODEL_A else
                      {'commission': pct(rules.commission_rate), 'commission_gst': pct(rules.commission_gst_rate),
                       'delivery_share': pct(rules.contribution_rate)}),
        }
    return out


def request_change(vendor, user, to_model):
    from .models import PricingModelRequest
    if to_model not in MODELS:
        raise ValueError('Choose Model A or Model B.')
    current = effective_model(vendor)
    target = vendor.pricing_model_next or current
    if to_model == target:
        raise ValueError(f'You are already on Model {to_model}.' if to_model == current
                         else f'Model {to_model} is already approved and starts soon.')
    with transaction.atomic():
        PricingModelRequest.objects.filter(vendor=vendor, status='pending').update(status='withdrawn')
        return PricingModelRequest.objects.create(vendor=vendor, from_model=current, to_model=to_model,
                                                  requested_by=user, terms=terms_for(vendor).get(to_model, {}))


def decide(req, approve, by, reason=''):
    """Approve (starts next midnight) or reject a pending request."""
    from vendors.models import Vendor
    if req.status != 'pending':
        raise ValueError('This request was already decided.')
    now = timezone.now()
    with transaction.atomic():
        req.status = 'approved' if approve else 'rejected'
        req.decided_by, req.decided_at, req.reason = by, now, reason[:300]
        if approve:
            req.starts_at = next_midnight(now)
            Vendor.objects.filter(pk=req.vendor_id).update(pricing_model_next=req.to_model, pricing_model_from=req.starts_at)
        req.save()
    try:
        from orders.views import create_notification
        when = timezone.localtime(req.starts_at).strftime('%d %b') if approve else ''
        create_notification(
            req.vendor.user, 'agreement',
            f'Model {req.to_model} approved' if approve else f'Model {req.to_model} not approved',
            (f'Your restaurant moves to Model {req.to_model} from {when}. Orders before that keep the old model.'
             if approve else f'UNIVERIN did not approve the change. {reason}'.strip()))
    except Exception:
        pass
    return req


# ── Prices shown to buyers ────────────────────────────────────────────────
class Pricer:
    """Turns a restaurant's own prices into what a buyer sees (Model A adds the margin).

    Sellers always see their own prices. Buyers see Model A prices only when the new
    billing is on for them, so the menu always matches what checkout charges.
    One Pricer per request; it remembers each restaurant.
    """

    def __init__(self, user=None):
        self.user = user if getattr(user, 'is_authenticated', False) else None
        self._cache = {}

    def rules_for(self, vendor):
        if vendor is None:
            return None
        if vendor.pk in self._cache:
            return self._cache[vendor.pk]
        rules = None
        if effective_model(vendor) == 'A' and not (self.user and vendor.user_id == self.user.id):
            from .config import active_config, billing_v2_enabled, rules_from_config
            if billing_v2_enabled(self.user):
                from dataclasses import replace
                from .commercial import apply_rules
                rules, _ = apply_rules(rules_from_config(active_config()), vendor)
                rules = replace(rules, pricing_model='A')
        self._cache[vendor.pk] = rules
        return rules

    def price(self, vendor, value):
        """One price (str/Decimal/None) as the buyer sees it, as a string like the API sends."""
        if value is None or value == '':
            return value
        rules = self.rules_for(vendor)
        if rules is None:
            return value
        from .engine import buyer_unit_price
        return str(buyer_unit_price(Decimal(str(value)), rules))

    def product(self, vendor, data):
        """Mark up a serialized product dict in place (price, mrp, sizes, customisation options)."""
        if self.rules_for(vendor) is None or not isinstance(data, dict):
            return data
        for key in ('price', 'mrp'):
            if data.get(key) is not None:
                data[key] = self.price(vendor, data[key])
        for v in data.get('variants') or []:
            for key in ('price', 'mrp'):
                if v.get(key) is not None:
                    v[key] = self.price(vendor, v[key])
        for group in data.get('customisations') or []:
            for opt in (group.get('options') or []) if isinstance(group, dict) else []:
                if isinstance(opt, dict) and opt.get('price'):
                    opt['price'] = float(self.price(vendor, opt['price']))
        data['price_model'] = 'A'
        return data
