"""UNIVERIN pricing engine (billing phase 1, Dec 2026).

Pure calculation: no database, no network. Every amount is a Decimal rounded
to paise with ROUND_HALF_UP. The same inputs always give the same result.

Rules come from the founder's billing document (Dec 2026):
- Food value F excludes restaurant GST. Restaurant GST (Section 9(5)) = F x rate.
- Commission = F x 10%, GST on commission 18%.
- Restaurant delivery contribution = F x 10% (not commission; pays the partner).
- Platform fee Rs 10 + 18% GST.
- Free delivery for the customer when F >= MOV (Rs 350); the contribution continues.
- Distance bands: up to 2 km Rs 20, up to 4 km Rs 30, up to 6 km Rs 40, beyond: unavailable.
- Delivery GST on the approved delivery taxable value.
- Partner pay = contribution + customer delivery fee.
- Restaurant settlement = F - commission - commission GST - contribution - TDS.

Tax points marked "CA" in PricingRules are settings, not decisions: they stay
configurable until the CA approves them.
"""
from dataclasses import dataclass, field, asdict
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Tuple

ENGINE_VERSION = '1'
PAISE = Decimal('0.01')
ZERO = Decimal('0.00')
HUNDRED = Decimal('100')

# How the delivery service's taxable value is worked out (CA to confirm).
DELIVERY_VALUE_FEE_PLUS_CONTRIBUTION = 'fee_plus_contribution'
DELIVERY_VALUE_FEE_ONLY = 'fee_only'


class NotServiceable(ValueError):
    """The delivery distance is beyond the last distance band."""


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(PAISE, rounding=ROUND_HALF_UP)


def pct(amount: Decimal, rate: Decimal) -> Decimal:
    return money(amount * rate / HUNDRED)


@dataclass(frozen=True)
class PricingRules:
    platform_fee: Decimal = Decimal('10.00')
    platform_gst_rate: Decimal = Decimal('18')
    commission_rate: Decimal = Decimal('10')
    commission_gst_rate: Decimal = Decimal('18')
    contribution_rate: Decimal = Decimal('10')
    mov: Decimal = Decimal('350.00')
    restaurant_gst_rate: Decimal = Decimal('5')          # CA: 9(5) restaurant rate
    delivery_gst_rate: Decimal = Decimal('5')            # CA: delivery service rate
    delivery_value_method: str = DELIVERY_VALUE_FEE_PLUS_CONTRIBUTION  # CA
    tds_rate: Decimal = Decimal('0')                     # CA: income-tax TDS
    # (upper limit in km inclusive, base fee), in increasing order.
    delivery_bands: Tuple[Tuple[Decimal, Decimal], ...] = (
        (Decimal('2.00'), Decimal('20.00')),
        (Decimal('4.00'), Decimal('30.00')),
        (Decimal('6.00'), Decimal('40.00')),
    )
    version: str = 'default'


@dataclass(frozen=True)
class LineItem:
    unit_price: Decimal   # excluding GST
    quantity: int


@dataclass(frozen=True)
class Discounts:
    restaurant_funded: Decimal = ZERO
    univerin_funded: Decimal = ZERO


@dataclass
class Breakdown:
    food_value: Decimal
    restaurant_discount: Decimal
    univerin_discount: Decimal
    food_taxable_value: Decimal
    restaurant_gst: Decimal
    commission: Decimal
    commission_gst: Decimal
    delivery_contribution: Decimal
    distance_km: Decimal
    distance_band_limit_km: Decimal
    band_delivery_fee: Decimal
    free_delivery: bool
    customer_delivery_fee: Decimal
    delivery_taxable_value: Decimal
    delivery_gst: Decimal
    platform_fee: Decimal
    platform_gst: Decimal
    customer_total: Decimal
    partner_compensation: Decimal
    restaurant_tds: Decimal
    restaurant_settlement: Decimal
    univerin_revenue: Decimal
    gst_liability: Decimal
    rules_version: str
    engine_version: str = ENGINE_VERSION
    notes: List[str] = field(default_factory=list)

    def as_dict(self):
        out = {}
        for key, value in asdict(self).items():
            out[key] = str(value) if isinstance(value, Decimal) else value
        return out


def delivery_band(distance_km, rules: PricingRules) -> Tuple[Decimal, Decimal]:
    """Return (band upper limit, base fee). Raises NotServiceable beyond the last band."""
    distance = Decimal(str(distance_km))
    if distance < 0:
        raise ValueError('Distance cannot be negative.')
    for limit, fee in rules.delivery_bands:
        if distance <= limit:
            return limit, money(fee)
    raise NotServiceable(
        f'Delivery is not available beyond {rules.delivery_bands[-1][0]} km.')


def calculate(items: List[LineItem], distance_km, rules: Optional[PricingRules] = None,
              discounts: Optional[Discounts] = None) -> Breakdown:
    """Work out every rupee of one order."""
    rules = rules or PricingRules()
    discounts = discounts or Discounts()
    if not items:
        raise ValueError('An order needs at least one item.')

    food_value = ZERO
    for item in items:
        if item.quantity <= 0 or Decimal(str(item.unit_price)) < 0:
            raise ValueError('Invalid item price or quantity.')
        food_value += Decimal(str(item.unit_price)) * item.quantity
    food_value = money(food_value)

    restaurant_discount = money(discounts.restaurant_funded)
    univerin_discount = money(discounts.univerin_funded)
    if restaurant_discount < 0 or univerin_discount < 0:
        raise ValueError('Discounts cannot be negative.')
    if restaurant_discount + univerin_discount > food_value:
        raise ValueError('Discounts cannot exceed the food value.')

    # A restaurant-funded discount lowers the value of the food sold.
    # A UNIVERIN-funded discount is UNIVERIN's cost; the restaurant is paid in full.
    food_taxable = food_value - restaurant_discount

    restaurant_gst = pct(food_taxable, rules.restaurant_gst_rate)
    commission = pct(food_taxable, rules.commission_rate)
    commission_gst = pct(commission, rules.commission_gst_rate)
    contribution = pct(food_taxable, rules.contribution_rate)

    band_limit, band_fee = delivery_band(distance_km, rules)
    # MOV is checked on food value excluding GST, before discounts.
    free_delivery = food_value >= rules.mov
    customer_delivery_fee = ZERO if free_delivery else band_fee

    if rules.delivery_value_method == DELIVERY_VALUE_FEE_ONLY:
        delivery_taxable = customer_delivery_fee
    else:
        delivery_taxable = customer_delivery_fee + contribution
    delivery_gst = pct(delivery_taxable, rules.delivery_gst_rate)

    platform_fee = money(rules.platform_fee)
    platform_gst = pct(platform_fee, rules.platform_gst_rate)

    customer_total = (food_taxable + restaurant_gst + customer_delivery_fee
                      + delivery_gst + platform_fee + platform_gst - univerin_discount)

    partner_compensation = contribution + customer_delivery_fee
    restaurant_tds = pct(food_taxable, rules.tds_rate)
    restaurant_settlement = (food_taxable - commission - commission_gst
                             - contribution - restaurant_tds)
    univerin_revenue = commission + platform_fee - univerin_discount
    gst_liability = restaurant_gst + commission_gst + delivery_gst + platform_gst

    notes = []
    if free_delivery:
        notes.append('Free delivery for the customer; the restaurant contribution still pays the partner.')

    return Breakdown(
        food_value=food_value,
        restaurant_discount=restaurant_discount,
        univerin_discount=univerin_discount,
        food_taxable_value=food_taxable,
        restaurant_gst=restaurant_gst,
        commission=commission,
        commission_gst=commission_gst,
        delivery_contribution=contribution,
        distance_km=Decimal(str(distance_km)),
        distance_band_limit_km=band_limit,
        band_delivery_fee=band_fee,
        free_delivery=free_delivery,
        customer_delivery_fee=customer_delivery_fee,
        delivery_taxable_value=delivery_taxable,
        delivery_gst=delivery_gst,
        platform_fee=platform_fee,
        platform_gst=platform_gst,
        customer_total=customer_total,
        partner_compensation=partner_compensation,
        restaurant_tds=restaurant_tds,
        restaurant_settlement=restaurant_settlement,
        univerin_revenue=univerin_revenue,
        gst_liability=gst_liability,
        rules_version=rules.version,
        notes=notes,
    )
