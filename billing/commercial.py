"""Apply admin commercial rules (restaurant > town > region > global) on top of
the approved PricingConfig, for one restaurant at one moment.

Returns the adjusted PricingRules and the list of rule versions used, which is
saved with the order so it keeps exactly the rates it was priced with.
"""
from dataclasses import replace
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

LEVEL_ORDER = ('restaurant', 'town', 'region', 'global')
FIELDS = ('commission_rate', 'contribution_rate', 'platform_fee', 'mov', 'margin_rate', 'allocation_rate')


def live_rules(at=None, extra=None, exclude_id=None):
    """Approved rules in effect at `at`, plus an optional proposed rule (simulation)."""
    from adminpanel.models import CommercialRule
    at = at or timezone.now()
    qs = (CommercialRule.objects.filter(status='approved', starts_at__lte=at)
          .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=at)))
    rules = [r for r in qs if r.id != exclude_id]
    if extra is not None:
        # A proposed rule replaces the rule it is meant to replace.
        rules = [r for r in rules if r.id != getattr(extra, 'replaces_id', None)] + [extra]
    return rules


def town_index():
    from adminpanel.models import Town
    return {t.name.strip().lower(): (t.id, t.region_id) for t in Town.objects.all()}


def pick(rules, vendor, rule_type, towns):
    town_id, region_id = towns.get((vendor.town or '').strip().lower(), (None, None))
    matches = {
        'restaurant': lambda r: r.vendor_id == vendor.id,
        'town': lambda r: town_id is not None and r.town_id == town_id,
        'region': lambda r: region_id is not None and r.region_id == region_id,
        'global': lambda r: True,
    }
    for level in LEVEL_ORDER:
        found = [r for r in rules if r.rule_type == rule_type and r.level == level and matches[level](r)]
        if found:
            return max(found, key=lambda r: r.starts_at)
    return None


def apply_rules(base, vendor, rules=None, towns=None, at=None):
    """(PricingRules, applied) for this vendor."""
    rules = live_rules(at) if rules is None else rules
    towns = town_index() if towns is None else towns
    changes, applied = {}, []
    for field in FIELDS:
        rule = pick(rules, vendor, field, towns)
        if rule is not None:
            changes[field] = Decimal(rule.value)
            applied.append({'rule_id': rule.id, 'type': field, 'level': rule.level,
                            'version': rule.version, 'value': str(rule.value)})
    out = replace(base, **changes) if changes else base
    if out.allocation_rate > out.margin_rate:        # never let the allocation exceed the margin
        out = replace(out, allocation_rate=out.margin_rate)
    return out, applied


class FreeDelivery:
    """From how much food a buyer gets free delivery, and what the cart adds to the food.

    With the new billing on for this buyer these are the same numbers checkout uses (₹350, or
    an admin's commercial rule); otherwise the shop's own saved limit. One per request: the
    rules are read once, however many shops are in the list.
    """

    def __init__(self, user=None):
        self.user, self._rules = user, None

    @classmethod
    def of(cls, request):
        holder = getattr(request, '_request', request)
        if holder is None:
            return cls()
        if not hasattr(holder, '_free_delivery'):
            holder._free_delivery = cls(getattr(request, 'user', None))
        return holder._free_delivery

    def rules_for(self, vendor):
        """This shop's rules under the new billing, or None while the old billing is used."""
        from .config import active_config, billing_v2_enabled, rules_from_config
        if not billing_v2_enabled(self.user):
            return None
        if self._rules is None:
            self._rules = (rules_from_config(active_config()), live_rules(), town_index())
        base, rules, towns = self._rules
        return apply_rules(base, vendor, rules, towns)[0]

    def above(self, vendor, shop_limit):
        rules = self.rules_for(vendor)
        return shop_limit if rules is None else float(rules.mov)

    def cart_rates(self, vendor):
        """For the cart's bill: GST on food and the platform fee with its GST. None = old billing."""
        rules = self.rules_for(vendor)
        if rules is None:
            return None
        fee = rules.platform_fee * (1 + rules.platform_gst_rate / 100)
        return {'food_gst': f'{rules.restaurant_gst_rate.normalize():f}', 'platform_fee': f'{fee:.2f}'}
