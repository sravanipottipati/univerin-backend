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

Model A (founder's brief, 13 Dec 2026): the restaurant is paid its own price in
full; UNIVERIN adds a margin (25%) to the buyer price. Out of the margin, a
delivery allocation (10% of the seller price) is funded by UNIVERIN, and the
rest (15%) is UNIVERIN's remaining gross margin. No commission, no restaurant
contribution. Model B is the commission model above and is unchanged.
"""
from dataclasses import dataclass, field, asdict
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Tuple

ENGINE_VERSION = '2'
PAISE = Decimal('0.01')
ZERO = Decimal('0.00')
HUNDRED = Decimal('100')

# How the delivery service's taxable value is worked out (CA to confirm).
DELIVERY_VALUE_FEE_PLUS_CONTRIBUTION = 'fee_plus_contribution'
DELIVERY_VALUE_FEE_ONLY = 'fee_only'

MODEL_A, MODEL_B = 'A', 'B'
# Model A: is the 5% food GST worked out on what the buyer pays or on the seller price? (CA)
FOOD_GST_ON_BUYER_PRICE, FOOD_GST_ON_SELLER_PRICE = 'buyer', 'seller'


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
    # Model A settings (all configurable; tax ones wait for the CA).
    pricing_model: str = MODEL_B
    margin_rate: Decimal = Decimal('25')
    allocation_rate: Decimal = Decimal('10')
    modela_food_gst_on: str = FOOD_GST_ON_BUYER_PRICE      # CA
    modela_margin_gst_rate: Decimal = Decimal('0')         # CA: GST inside UNIVERIN's margin, if any
    modela_delivery_value_method: str = DELIVERY_VALUE_FEE_ONLY  # CA
    # Launch offer (sir, 28 Dec 2026): when delivery is free for the buyer, UNIVERIN pays
    # the partner the normal band fee, so riders do not earn less. Switch FREE_DELIVERY_RIDER_PAY_ENABLED.
    univerin_pays_free_delivery: bool = False
    # Switch RIDER_PAY_FOOD_SHARE_ONLY: the partner gets only the food share; a delivery fee the buyer pays stays with UNIVERIN.
    rider_food_share_only: bool = False
    # Founder, 31 Dec 2026 (switch SMART_DELIVERY_FEES): up to 6 km free from the MOV (Rs 199), else
    # Rs 10 a km; 6-8 km free from Rs 499, else the band fee; 8-10 km free from Rs 799, else the band fee.
    # The partner gets the food share plus the fee the buyer paid, at least Rs 25 (UNIVERIN adds the rest).
    smart_delivery: bool = False
    near_km: Decimal = Decimal('6')
    per_km_fee: Decimal = Decimal('10')
    free_from_8km: Decimal = Decimal('499')
    free_from_10km: Decimal = Decimal('799')
    partner_minimum: Decimal = Decimal('25')
    # Founder's finance document (1 Jan 2027), switch DOC_PRICING, values in Super Admin -> Pricing settings:
    # rider gets MAX(share, per_km x km, minimum); free delivery when the food reaches the MOV of its
    # distance band, else the buyer pays only the shortfall; UNIVERIN pays the rest. Whole rupees.
    doc_pricing: bool = False
    mov_bands: Tuple[Tuple[Decimal, Decimal], ...] = ()      # (up to km, MOV)
    round_rupee: bool = False
    settings_version: str = ''


def buyer_unit_price(seller_price, rules: 'PricingRules') -> Decimal:
    """The price a buyer sees for one unit: the seller price, plus the margin in Model A."""
    price = money(seller_price)
    if rules.pricing_model == MODEL_A:
        up = price * (HUNDRED + Decimal(rules.margin_rate)) / HUNDRED
        return rupee(up) if rules.round_rupee else money(up)     # whole rupees on the menu (founder, 1 Jan 2027)
    return price


def check_model_a(rules: 'PricingRules'):
    if not 0 <= Decimal(rules.allocation_rate) <= Decimal(rules.margin_rate):
        raise ValueError('The delivery allocation cannot be more than the UNIVERIN margin.')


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
    pricing_model: str = MODEL_B
    seller_food_value: Decimal = ZERO      # what the restaurant priced the food at
    univerin_margin: Decimal = ZERO        # Model A: buyer price - seller price
    delivery_allocation: Decimal = ZERO    # Model A: part of the margin that pays delivery
    remaining_margin: Decimal = ZERO       # Model A: margin - allocation (gross, not profit)
    margin_gst: Decimal = ZERO             # Model A: GST inside the margin (CA; 0 until approved)
    engine_version: str = ENGINE_VERSION
    rider_target: Decimal = ZERO           # DOC_PRICING: MAX(share, km x rate, minimum), whole rupees
    delivery_subsidy: Decimal = ZERO       # DOC_PRICING: paid by UNIVERIN to the rider
    mov_applied: Decimal = ZERO            # DOC_PRICING: free-delivery MOV of this distance
    round_off: Decimal = ZERO              # whole-rupee total: + or - paise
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


RUPEE = Decimal('1')


def rupee(value) -> Decimal:
    """Whole rupees, half up (28.3 -> 28, 28.5 -> 29, 28.7 -> 29), kept with 2 decimals."""
    return Decimal(str(value)).quantize(RUPEE, rounding=ROUND_HALF_UP).quantize(PAISE)


def doc_split(share, distance_km, food_for_mov, rules: PricingRules) -> dict:
    """The founder's delivery rule (finance document 1.2 and 1.3)."""
    distance = Decimal(str(distance_km))
    mov = None
    for limit, value in rules.mov_bands:
        if distance <= limit:
            mov = money(value)
            break
    if mov is None:
        raise NotServiceable(f'Delivery is not available beyond {rules.mov_bands[-1][0]} km.')
    target = max(share, distance * Decimal(rules.per_km_fee), Decimal(rules.partner_minimum))
    pay = rupee(target) if rules.round_rupee else money(target)
    need = max(ZERO, pay - share)
    free = food_for_mov >= mov
    if free:
        fee, subsidy = ZERO, need
    else:
        fee = rupee(need) if rules.round_rupee else money(need)
        subsidy = need - fee                      # only the rounding: a few paise either way
    return {'mov': mov, 'target': pay, 'free': free, 'fee': fee, 'subsidy': subsidy, 'pay': share + fee + subsidy}


def delivery_terms(food_value, distance_km, band_limit, band_fee, rules: PricingRules, share=ZERO):
    """(free delivery?, fee the buyer pays) for this food value and distance."""
    if rules.doc_pricing:
        d = doc_split(share, distance_km, food_value, rules)
        return d['free'], d['fee']
    if not rules.smart_delivery:
        free = food_value >= rules.mov
        return free, (ZERO if free else band_fee)
    distance = Decimal(str(distance_km))
    if band_limit <= rules.near_km:
        free_from, fee = rules.mov, money(distance * Decimal(rules.per_km_fee))
    elif band_limit <= Decimal('8'):
        free_from, fee = Decimal(rules.free_from_8km), band_fee
    else:
        free_from, fee = Decimal(rules.free_from_10km), band_fee
    free = food_value >= free_from
    return free, (ZERO if free else fee)


def partner_terms(share, customer_delivery_fee, band_fee, free_delivery, rules: PricingRules,
                  distance_km=ZERO, food_value=ZERO):
    """(partner pay, UNIVERIN's top-up to the partner, delivery fee UNIVERIN keeps)."""
    if rules.doc_pricing:
        d = doc_split(share, distance_km, food_value, rules)
        return d['pay'], d['subsidy'], ZERO
    if rules.smart_delivery:
        pay = share + customer_delivery_fee
        top_up = max(ZERO, money(rules.partner_minimum) - pay)
        return pay + top_up, top_up, ZERO
    pay = share + customer_delivery_fee
    rider_support = band_fee if (free_delivery and rules.univerin_pays_free_delivery) else ZERO
    pay += rider_support
    if rules.rider_food_share_only:
        return share, ZERO, customer_delivery_fee
    return pay, rider_support, ZERO


def calculate(items: List[LineItem], distance_km, rules: Optional[PricingRules] = None,
              discounts: Optional[Discounts] = None) -> Breakdown:
    """Work out every rupee of one order. Item prices are the restaurant's own prices."""
    rules = rules or PricingRules()
    discounts = discounts or Discounts()
    if rules.pricing_model == MODEL_A:
        return _calculate_model_a(items, distance_km, rules, discounts)
    if rules.pricing_model != MODEL_B:
        raise ValueError('Unknown pricing model.')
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
    free_delivery, customer_delivery_fee = delivery_terms(food_value, distance_km, band_limit, band_fee, rules,
                                                          share=contribution)

    if rules.delivery_value_method == DELIVERY_VALUE_FEE_ONLY:
        delivery_taxable = customer_delivery_fee
    else:
        delivery_taxable = customer_delivery_fee + contribution
    delivery_gst = pct(delivery_taxable, rules.delivery_gst_rate)

    platform_fee = money(rules.platform_fee)
    platform_gst = pct(platform_fee, rules.platform_gst_rate)

    customer_total = (food_taxable + restaurant_gst + customer_delivery_fee
                      + delivery_gst + platform_fee + platform_gst - univerin_discount)
    round_off = ZERO
    if rules.round_rupee:                     # GST lines stay exact; only the total is rounded
        round_off = rupee(customer_total) - customer_total
        customer_total += round_off

    partner_compensation, rider_support, fee_kept = partner_terms(
        contribution, customer_delivery_fee, band_fee, free_delivery, rules, distance_km, food_value)
    doc = doc_split(contribution, distance_km, food_value, rules) if rules.doc_pricing else {}
    restaurant_tds = pct(food_taxable, rules.tds_rate)
    restaurant_settlement = (food_taxable - commission - commission_gst
                             - contribution - restaurant_tds)
    univerin_revenue = commission + platform_fee - univerin_discount - rider_support + fee_kept + round_off
    gst_liability = restaurant_gst + commission_gst + delivery_gst + platform_gst

    notes = ['Smart delivery fees (founder, 31 Dec 2026).'] if rules.smart_delivery else []
    if rules.doc_pricing:
        notes.append(f'Finance document pricing, settings version {rules.settings_version}.')
    if rider_support:
        notes.append(f'UNIVERIN adds {rider_support} to the partner pay.')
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
        pricing_model=MODEL_B,
        seller_food_value=food_value,
        rider_target=doc.get('target', ZERO),
        delivery_subsidy=doc.get('subsidy', ZERO),
        mov_applied=doc.get('mov', ZERO),
        round_off=round_off,
        notes=notes,
    )


def _calculate_model_a(items, distance_km, rules, discounts) -> Breakdown:
    check_model_a(rules)
    if not items:
        raise ValueError('An order needs at least one item.')
    seller_value, buyer_value = ZERO, ZERO
    for item in items:
        if item.quantity <= 0 or Decimal(str(item.unit_price)) < 0:
            raise ValueError('Invalid item price or quantity.')
        seller_value += money(item.unit_price) * item.quantity
        buyer_value += buyer_unit_price(item.unit_price, rules) * item.quantity
    seller_value, buyer_value = money(seller_value), money(buyer_value)

    restaurant_discount = money(discounts.restaurant_funded)
    univerin_discount = money(discounts.univerin_funded)
    if restaurant_discount < 0 or univerin_discount < 0:
        raise ValueError('Discounts cannot be negative.')
    # The restaurant bears its own discount in full and UNIVERIN keeps its margin.
    if restaurant_discount > seller_value:
        raise ValueError('A restaurant discount cannot be more than the restaurant price.')
    if restaurant_discount + univerin_discount > buyer_value:
        raise ValueError('Discounts cannot exceed the food value.')

    margin = buyer_value - seller_value
    allocation = pct(seller_value, rules.allocation_rate)
    if allocation > margin:
        allocation = margin
    margin_gst = pct(margin, rules.modela_margin_gst_rate) if rules.modela_margin_gst_rate else ZERO
    remaining = margin - allocation

    food_taxable = buyer_value - restaurant_discount          # what the buyer pays for food
    gst_base = food_taxable if rules.modela_food_gst_on == FOOD_GST_ON_BUYER_PRICE else seller_value - restaurant_discount
    restaurant_gst = pct(gst_base, rules.restaurant_gst_rate)

    band_limit, band_fee = delivery_band(distance_km, rules)
    # MOV on the price the buyer sees
    free_delivery, customer_delivery_fee = delivery_terms(buyer_value, distance_km, band_limit, band_fee, rules,
                                                          share=allocation)
    if rules.modela_delivery_value_method == DELIVERY_VALUE_FEE_ONLY:
        delivery_taxable = customer_delivery_fee
    else:
        delivery_taxable = customer_delivery_fee + allocation
    delivery_gst = pct(delivery_taxable, rules.delivery_gst_rate)

    platform_fee = money(rules.platform_fee)
    platform_gst = pct(platform_fee, rules.platform_gst_rate)
    customer_total = (food_taxable + restaurant_gst + customer_delivery_fee
                      + delivery_gst + platform_fee + platform_gst - univerin_discount)
    round_off = ZERO
    if rules.round_rupee:                     # GST lines stay exact; only the total is rounded
        round_off = rupee(customer_total) - customer_total
        customer_total += round_off

    partner_compensation, rider_support, fee_kept = partner_terms(
        allocation, customer_delivery_fee, band_fee, free_delivery, rules, distance_km, buyer_value)
    doc = doc_split(allocation, distance_km, buyer_value, rules) if rules.doc_pricing else {}
    restaurant_tds = pct(seller_value - restaurant_discount, rules.tds_rate)
    restaurant_settlement = seller_value - restaurant_discount - restaurant_tds   # no commission, no delivery deduction
    univerin_revenue = remaining - margin_gst + platform_fee - univerin_discount - rider_support + fee_kept + round_off
    gst_liability = restaurant_gst + delivery_gst + platform_gst + margin_gst

    notes = ['Model A: restaurant is paid its own price; the delivery allocation is funded by UNIVERIN from its margin.']
    if rules.smart_delivery:
        notes.append('Smart delivery fees (founder, 31 Dec 2026).')
    if rules.doc_pricing:
        notes.append(f'Finance document pricing, settings version {rules.settings_version}.')
    if rider_support:
        notes.append(f'UNIVERIN adds {rider_support} to the partner pay.')
    if free_delivery:
        notes.append('Free delivery for the customer; the UNIVERIN delivery allocation still pays the partner.')

    return Breakdown(
        food_value=buyer_value,
        restaurant_discount=restaurant_discount,
        univerin_discount=univerin_discount,
        food_taxable_value=food_taxable,
        restaurant_gst=restaurant_gst,
        commission=ZERO,
        commission_gst=ZERO,
        delivery_contribution=ZERO,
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
        pricing_model=MODEL_A,
        seller_food_value=seller_value,
        univerin_margin=margin,
        delivery_allocation=allocation,
        remaining_margin=remaining,
        margin_gst=margin_gst,
        rider_target=doc.get('target', ZERO),
        delivery_subsidy=doc.get('subsidy', ZERO),
        mov_applied=doc.get('mov', ZERO),
        round_off=round_off,
        notes=notes,
    )
