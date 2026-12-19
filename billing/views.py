"""Billing phase 1: checkout quote for the app's bill screen."""
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .config import billing_v2_enabled
from .engine import NotServiceable


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def checkout_quote(request):
    """POST {vendor_id, items, delivery_latitude, delivery_longitude}.

    Returns {"enabled": false} while the new billing is switched off, so the app
    keeps its current bill. When on, returns the server's full breakdown; the
    app shows these numbers and never calculates money itself.
    """
    if not billing_v2_enabled(request.user):
        return Response({'enabled': False})

    from vendors.models import Vendor
    from .checkout import checkout_v2

    data = request.data
    try:
        vendor = Vendor.objects.get(id=data.get('vendor_id'), status='approved')
    except (Vendor.DoesNotExist, ValueError, TypeError):
        return Response({'error': 'Shop not found or not approved'}, status=404)

    args = (vendor, data.get('items'), data.get('delivery_latitude'), data.get('delivery_longitude'))
    try:
        result = checkout_v2(*args, buyer=request.user)
    except NotServiceable as exc:
        return Response({'enabled': True, 'serviceable': False, 'error': str(exc)}, status=400)
    except (ValueError, TypeError, ArithmeticError) as exc:
        return Response({'error': str(exc)}, status=400)

    # Restaurant coupons (12 Dec 2026): the chosen one, or the best one when
    # the buyer has not chosen ('auto'); '' means the buyer removed it.
    from offers import rewards, univerin
    from offers.online import best, online_coupons
    from offers.views import headline
    food = result['billing']['food_value']
    wanted = data.get('coupon_code')
    code = best(vendor, request.user, food, result['items']) if wanted in (None, 'auto') else (wanted or '').strip()
    coupon_error = None
    if code:
        try:
            result = checkout_v2(*args, buyer=request.user, coupon_code=code)
        except (ValueError, TypeError, ArithmeticError) as exc:
            coupon_error = str(exc)
    available = [{'code': c.code, 'name': c.name, 'headline': headline(c), 'paid_by': 'restaurant'}
                 for c in online_coupons(vendor, request.user)]
    # UNIVERIN's own offers: only those that fit something in this cart.
    available += [{'code': o.code, 'name': o.name, 'headline': univerin.headline(o), 'paid_by': 'univerin'}
                  for o in univerin.live_for(vendor, request.user) if univerin.eligible_value(o, result['items']) > 0]
    available += [{'code': r.code, 'name': rewards.name(r), 'headline': rewards.headline(r), 'paid_by': 'univerin', 'reward': True,
                   'kind': r.kind, 'milestone': r.milestone, 'amount': str(r.amount), 'expires_at': r.expires_at.isoformat()}
                  for r in rewards.usable(vendor, request.user, food)]

    return Response({
        'enabled': True,
        'serviceable': True,
        'breakdown': result['billing'],
        'amount_paise': result['amount_paise'],
        'coupon': result['billing'].get('coupon'),
        'coupon_error': coupon_error,
        'available_coupons': available,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def multi_shop_quote(request):
    """POST {shops: [{vendor_id, items, coupon_code?}], delivery_latitude, delivery_longitude}.

    Price check for a cart with many shops (multi-shop cart, step 1). Returns
    {"enabled": false} while it is switched off. It saves nothing.
    """
    from .multi_shop import MultiShopError, buyer_view, max_shops, multi_shop_enabled, price_shops
    if not multi_shop_enabled(request.user):
        return Response({'enabled': False})
    data = request.data
    try:
        priced = price_shops(data.get('shops'), data.get('delivery_latitude'),
                             data.get('delivery_longitude'), request.user)
    except MultiShopError as exc:
        return Response({'enabled': True, 'max_shops': max_shops(), 'error': str(exc)}, status=400)
    return Response({'enabled': True, 'max_shops': max_shops(), **buyer_view(priced)})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_agreement(request):
    """The terms a restaurant works under (seller app → My agreement).

    Shows the terms in use now and, while the new billing is still being
    approved, the terms that will apply when it is switched on, including any
    special commission agreed for this restaurant (Commercial rules).
    """
    from decimal import Decimal
    from django.conf import settings
    from django.utils import timezone

    from orders.commission import PLATFORM_COMMISSION_RATE
    from orders.checkout_pricing import PLATFORM_FEE
    from .commercial import apply_rules, live_rules
    from .config import active_config, rules_from_config

    vendor = getattr(request.user, 'vendor', None) if request.user.user_type == 'vendor' else None
    if vendor is None:
        return Response({'error': 'Only restaurants have an agreement.'}, status=403)
    pct = lambda d: f'{Decimal(d).normalize():f}%'
    rules, applied = apply_rules(rules_from_config(active_config()), vendor)
    special = []
    by_id = {r.id: r for r in live_rules()}
    for a in applied:
        r = by_id.get(a['rule_id'])
        if r:
            special.append({'name': r.name, 'type': a['type'], 'value': a['value'],
                            'until': r.ends_at and timezone.localtime(r.ends_at).strftime('%d %b %Y')})
    new_terms = {
        'commission': pct(rules.commission_rate), 'commission_gst': pct(rules.commission_gst_rate),
        'delivery_share': pct(rules.contribution_rate), 'free_delivery_above': f'₹{rules.mov:.0f}',
        'food_gst': pct(rules.restaurant_gst_rate), 'tds': pct(rules.tds_rate),
        'platform_fee': f'₹{rules.platform_fee:.0f} + {pct(rules.platform_gst_rate)} GST (paid by the customer)',
    }
    current_terms = {
        'commission': pct(PLATFORM_COMMISSION_RATE), 'commission_gst': '18%', 'tcs': '1%',
        'platform_fee': f'₹{PLATFORM_FEE:.0f} + 18% GST (paid by the customer)',
    }
    v2_for_all = getattr(settings, 'BILLING_V2_ENABLED', False)
    from .choice import effective_model, terms_for
    from .models import PricingModelRequest
    pending = PricingModelRequest.objects.filter(vendor=vendor, status='pending').first()
    model = {
        'current': effective_model(vendor),
        'next': vendor.pricing_model_next or None,
        'next_from': vendor.pricing_model_from and timezone.localtime(vendor.pricing_model_from).strftime('%d %b %Y'),
        'pending': pending and {'to': pending.to_model, 'at': pending.requested_at.isoformat()},
        'models': terms_for(vendor),
    }
    return Response({
        'model': model,
        'shop': vendor.shop_name,
        'in_use': 'new' if v2_for_all else 'current',
        'current_terms': None if v2_for_all else current_terms,
        'new_terms': new_terms,
        'special': special,
        'rules': [
            'Accept or reject each order within 10 minutes; orders not accepted in time are cancelled and refunded.',
            'Keep shop timings, breaks and the Open switch up to date; customers cannot order while you are closed.',
            'Coupons you create are paid by your restaurant. Dine-in coupons are applied on your own bill.',
            'Payouts are made after each settlement period, to the bank account in your shop details.',
            'An FSSAI licence number and certificate photo must be kept on file.',
        ],
        'note': 'UNIVERIN informs you before any change to these terms. Questions: contact UNIVERIN support.',
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def choose_model(request):
    """Seller asks to move to Model A or B; an admin approves; it starts the next day."""
    from .choice import request_change
    vendor = getattr(request.user, 'vendor', None) if request.user.user_type == 'vendor' else None
    if vendor is None:
        return Response({'error': 'Only restaurants can choose a billing model.'}, status=403)
    if request.data.get('accept') is not True:
        return Response({'error': 'Please accept the terms of the model.'}, status=400)
    try:
        req = request_change(vendor, request.user, str(request.data.get('model') or '').upper())
    except ValueError as e:
        return Response({'error': str(e)}, status=400)
    return Response({'ok': True, 'pending': {'to': req.to_model, 'at': req.requested_at.isoformat()}}, status=201)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def current_terms(request):
    """The terms a new restaurant starts with, for the seller registration page."""
    from orders.commission import PLATFORM_COMMISSION_RATE
    from .config import active_config, rules_from_config
    rules, new = rules_from_config(active_config()), billing_v2_enabled()
    text = lambda d: f'{d.normalize():f}'
    from .choice import NEW_SHOP_MODEL
    model_a = new and NEW_SHOP_MODEL == 'A'
    return Response({
        'new': new,
        'model': NEW_SHOP_MODEL if new else None,
        'margin': text(rules.margin_rate) if model_a else None,          # added to the menu price; the shop gets its full price
        'commission': '0' if model_a else text(rules.commission_rate if new else PLATFORM_COMMISSION_RATE),
        'delivery_share': text(rules.contribution_rate) if new and not model_a else '0',
        'free_delivery_above': text(rules.mov),
    })
