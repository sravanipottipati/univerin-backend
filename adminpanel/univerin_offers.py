"""Offers UNIVERIN pays for (founder, 15 Dec 2026).

The discount is UNIVERIN's own money, so nothing starts without the Super Admin.
The Super Admin creates offers directly. Other admins with the promotions permission
ask for an offer in their own towns; it waits until the Super Admin approves it, and
any change to it waits again (founder, 19 Dec 2026).
"""
import re
import uuid
from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.response import Response

from billing.config import active_config, rules_from_config
from billing.engine import HUNDRED, MODEL_A, MODEL_B, Discounts, LineItem, calculate
from offers import univerin
from offers.models import LIFETIME_YEAR, RestaurantCoupon, UniverinOffer, UniverinOfferUse
from offers.service import CouponError, money, parse_amount
from vendors.models import FoodCategory, Product, Vendor

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, town_q
from .models import Town
from .views import AdminView

ONLY_SUPER = 'Only the Super Admin can change this offer.'


def loss_note(discount_type, value, max_discount, min_order):
    """A warning when one order can cost UNIVERIN more than it earns (standard rates), else ''."""
    low = min_order if min_order > 0 else Decimal('100')
    points = {low}
    if discount_type == 'percent' and max_discount and value > 0:
        points.add(max(low, money(max_discount * HUNDRED / value)))   # where the maximum is reached
    rules = rules_from_config(active_config())
    worst = None
    for food in points:
        off = money(food * value / HUNDRED) if discount_type == 'percent' else value
        if discount_type == 'percent' and max_discount:
            off = min(off, max_discount)
        for model in (MODEL_A, MODEL_B):
            price = money(food * HUNDRED / (HUNDRED + rules.margin_rate)) if model == MODEL_A else food
            b = calculate([LineItem(price, 1)], rules.delivery_bands[0][0], replace(rules, pricing_model=model))
            keep = b.univerin_revenue - min(off, b.food_value)
            if worst is None or keep < worst[0]:
                worst = (keep, food, off)
    if worst[0] >= 0:
        return ''
    return (f'On an order with \u20b9{worst[1]:.0f} of food, the discount is \u20b9{worst[2]:.0f} and UNIVERIN loses about '
            f'\u20b9{-worst[0]:.0f}. You can still save it.')


def offer_json(o):
    agg = o.uses.filter(released_at__isnull=True).aggregate(n=Count('id'), spent=Sum('discount'), food=Sum('food_value'))
    used = agg['spent'] or Decimal('0')
    left = max(Decimal('0'), o.budget - used)
    return {
        'id': str(o.id), 'name': o.name, 'code': o.code, 'headline': univerin.headline(o),
        'discount_type': o.discount_type, 'discount_value': str(money(o.discount_value)),
        'max_discount': str(money(o.max_discount)) if o.max_discount else '', 'min_order': str(money(o.min_order)),
        'target': o.target, 'target_label': o.get_target_display(), 'towns': o.towns, 'categories': o.categories,
        'vendors': [{'id': str(v.id), 'name': v.shop_name, 'town': v.town} for v in o.vendors.all()],
        'products': [{'id': str(p.id), 'name': p.name, 'shop': p.vendor.shop_name} for p in o.products.all()],
        'starts_on': timezone.localtime(o.starts_at).date().isoformat(), 'lifetime': o.lifetime,
        'ends_on': '' if o.lifetime else timezone.localtime(o.ends_at - timedelta(seconds=1)).date().isoformat(),
        'per_buyer_limit': o.per_buyer_limit, 'budget': str(money(o.budget)), 'spent': str(money(used)),
        'left': str(money(left)), 'uses': agg['n'] or 0, 'food_sold': str(money(agg['food'] or 0)),
        'status': o.status, 'state': univerin.state(o, left), 'created_by': o.created_by,
        'model_a_only': o.model_a_only, 'first_order_only': o.first_order_only, 'proposed': o.proposed, 'decided_by': o.decided_by, 'decision_note': o.decision_note,
        'version': o.updated_at.isoformat(),
        'loss_note': loss_note(o.discount_type, o.discount_value, o.max_discount, o.min_order),
    }


def snapshot(o):
    """For the audit log."""
    d = offer_json(o)
    out = {k: d[k] for k in ('code', 'headline', 'target', 'towns', 'categories', 'starts_on', 'ends_on', 'lifetime',
                             'per_buyer_limit', 'budget', 'status', 'model_a_only', 'first_order_only')}
    out['restaurants'] = [v['name'] for v in d['vendors']]
    out['products'] = [p['name'] for p in d['products']]
    return out


def _names(raw):
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(' '.join(str(x).split())[:100] for x in raw if str(x).strip()))


def _ids(raw):
    try:
        return {uuid.UUID(str(x)) for x in (raw or [])}
    except (ValueError, TypeError):
        raise CouponError('Something in the list is not valid. Choose again.')


def read_money_rules(data):
    """Discount type, value, maximum and minimum order, checked."""
    t = data.get('discount_type')
    if t not in ('percent', 'flat'):
        raise CouponError('Choose % off or \u20b9 off.')
    v = parse_amount(data.get('discount_value'), 'Discount')
    if v <= 0:
        raise CouponError('Discount must be more than 0.')
    top = None
    if t == 'percent':
        if v > 100:
            raise CouponError('The percentage can be at most 100.')
        if data.get('max_discount') in (None, ''):
            raise CouponError('Give the maximum discount in \u20b9 for a % offer.')
        top = parse_amount(data.get('max_discount'), 'Maximum discount')
        if top < 1:
            raise CouponError('The maximum discount must be at least \u20b91.')
    return {'discount_type': t, 'discount_value': v, 'max_discount': top,
            'min_order': parse_amount(data.get('min_order') or 0, 'Minimum order')}


def read_offer(data, o=None):
    """Validate the form; returns (fields, vendors, products)."""
    f = read_money_rules(data)
    f['name'] = (data.get('name') or '').strip()[:80]
    if len(f['name']) < 3:
        raise CouponError('Give the offer a name.')
    f['code'] = re.sub(r'[^A-Z0-9]', '', str(data.get('code') or '').upper())
    if not 4 <= len(f['code']) <= 20:
        raise CouponError('Offer code: 4 to 20 letters or numbers.')
    if o and o.code != f['code'] and o.uses.exists():
        raise CouponError('The code cannot change after buyers have used the offer.')
    if (UniverinOffer.objects.filter(code=f['code']).exclude(pk=o.pk if o else None).exists()
            or RestaurantCoupon.objects.filter(code=f['code']).exists()):
        raise CouponError('This code is already used. Choose another.')

    f['budget'] = parse_amount(data.get('budget'), 'Total budget')
    first = f['discount_value'] if f['discount_type'] == 'flat' else f['max_discount']
    if f['budget'] < first:
        raise CouponError('The total budget must cover at least one discount.')
    if o and f['budget'] < univerin.spent(o):
        raise CouponError('The budget cannot be less than what is already spent.')
    try:
        f['per_buyer_limit'] = int(data.get('per_buyer_limit') or 1)
    except (TypeError, ValueError):
        raise CouponError('Uses per buyer must be a number.')
    if not 1 <= f['per_buyer_limit'] <= 100:
        raise CouponError('Uses per buyer must be between 1 and 100.')

    tz = timezone.get_current_timezone()

    def day(raw, label):
        try:
            d = parse_date(str(raw))
        except ValueError:
            d = None
        if not d:
            raise CouponError(f'{label}: choose a date.')
        return d
    start = data.get('starts_on')
    if not start:
        f['starts_at'] = o.starts_at if o else timezone.now()
    else:
        start = day(start, 'Start date')
        same = o and timezone.localtime(o.starts_at).date() == start
        f['starts_at'] = o.starts_at if same else datetime.combine(start, time.min, tz)
    if data.get('lifetime') in (True, 'true', 1, '1'):
        end = parse_date(f'{LIFETIME_YEAR}-06-30')
    else:
        end = day(data.get('ends_on'), 'End date')
        if end.year >= LIFETIME_YEAR:
            raise CouponError('Choose Lifetime for an offer with no end date.')
    f['ends_at'] = datetime.combine(end + timedelta(days=1), time.min, tz)
    if f['ends_at'] <= f['starts_at']:
        raise CouponError('Choose an end date after the start date.')

    f['model_a_only'] = data.get('model_a_only') in (True, 'true', 1, '1')
    f['first_order_only'] = data.get('first_order_only') in (True, 'true', 1, '1')
    f['target'] = data.get('target')
    if f['target'] not in dict(UniverinOffer.TARGETS):
        raise CouponError('Choose where the offer works.')
    f['towns'] = _names(data.get('towns')) if f['target'] == 'towns' else []
    f['categories'] = _names(data.get('categories')) if f['target'] == 'categories' else []
    vendors, products = [], []
    if f['target'] == 'restaurants':
        ids = _ids(data.get('vendor_ids'))
        vendors = list(Vendor.objects.filter(id__in=ids))
        if len(vendors) != len(ids):
            raise CouponError('A chosen restaurant was not found. Choose again.')
    if f['target'] == 'products':
        ids = _ids(data.get('product_ids'))
        products = list(Product.objects.filter(id__in=ids))
        if len(products) != len(ids):
            raise CouponError('A chosen product was not found. Choose again.')
    if f['target'] != 'all' and not (f['towns'] or f['categories'] or vendors or products):
        raise CouponError('Choose at least one ' + {'towns': 'town', 'restaurants': 'restaurant', 'categories': 'category',
                                                    'products': 'product'}[f['target']] + '.')
    return f, vendors, products


def save_offer(o, f, vendors, products):
    for k, v in f.items():
        setattr(o, k, v)
    o.save()
    o.vendors.set(vendors)
    o.products.set(products)


def outside_area(me, target, towns, vendors, products):
    """Why this admin may not ask for the offer, or ''. Admins of some towns stay inside them."""
    if allowed_towns(me) is None:
        return ''
    if target in ('all', 'categories'):
        return 'Choose your town, or restaurants or products in your town.'
    places = towns if target == 'towns' else [v.town for v in vendors] if target == 'restaurants' else [p.vendor.town for p in products]
    return '' if places and all(me.sees_town(t) for t in places) else 'You can only choose places in your own towns.'


def may_touch(me, o):
    """The Super Admin: every offer. Others: offers asked for by an admin, fully inside their towns."""
    if me.is_super_admin:
        return True
    return o.proposed and not outside_area(me, o.target, o.towns, o.vendors.all(), o.products.select_related('vendor'))


def wait_again(o):
    o.status, o.decided_by, o.decided_at, o.decision_note = 'pending', '', None, ''


def listing():
    return UniverinOffer.objects.prefetch_related('vendors', 'products__vendor')


class UniverinOffersView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def get(self, request):
        me = request.user
        uses = UniverinOfferUse.objects.select_related('offer', 'order__vendor', 'buyer')
        towns = allowed_towns(me)
        if towns is not None:
            uses = uses.filter(town_q('order__vendor__town', towns))
        offers = [{**offer_json(o), 'can_change': o.status != 'ended' and may_touch(me, o)} for o in listing()[:200]]
        month = uses.filter(released_at__isnull=True, used_at__gte=timezone.now() - timedelta(days=30)).aggregate(
            n=Count('id'), spent=Sum('discount'), food=Sum('food_value'))
        return Response({
            'offers': offers, 'can_manage': me.is_super_admin, 'all_towns': towns is None,
            'waiting': sum(o['status'] == 'pending' for o in offers),
            'last_30_days': {'uses': month['n'] or 0, 'spent': str(money(month['spent'] or 0)), 'food': str(money(month['food'] or 0))},
            'recent': [{'id': u.id, 'code': u.offer.code, 'order': u.order.order_number, 'shop': u.order.vendor.shop_name,
                        'customer': u.buyer.full_name, 'food': str(u.food_value), 'discount': str(u.discount),
                        'at': u.used_at.isoformat(), 'returned': bool(u.released_at)} for u in uses[:50]]})

    def post(self, request):
        me = request.user
        try:
            f, vendors, products = read_offer(request.data)
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        if not me.is_super_admin:
            error = outside_area(me, f['target'], f['towns'], vendors, products)
            if error:
                return Response({'error': error}, status=400)
        with transaction.atomic():
            o = UniverinOffer(created_by=me.full_name or me.email, proposed=not me.is_super_admin,
                              status='active' if me.is_super_admin else 'pending')
            save_offer(o, f, vendors, products)
            audit(request, 'univerin_offer_created' if me.is_super_admin else 'univerin_offer_requested', entity='univerin_offer', entity_id=o.id, after=snapshot(o))
        return Response({'offer': offer_json(o)}, status=201)


class UniverinOfferView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def patch(self, request, offer_id):
        me = request.user
        with transaction.atomic():
            o = UniverinOffer.objects.select_for_update().filter(id=offer_id).first()
            if not o:
                return Response({'error': 'Not found'}, status=404)
            if not may_touch(me, o):
                return Response({'error': ONLY_SUPER}, status=403)
            if o.status == 'ended':
                return Response({'error': 'This offer has ended. Create a new one.'}, status=400)
            before = snapshot(o)
            try:
                f, vendors, products = read_offer(request.data, o)
            except CouponError as e:
                return Response({'error': str(e)}, status=400)
            if not me.is_super_admin:
                error = outside_area(me, f['target'], f['towns'], vendors, products)
                if error:
                    return Response({'error': error}, status=400)
                wait_again(o)
            save_offer(o, f, vendors, products)
            audit(request, 'univerin_offer_changed', entity='univerin_offer', entity_id=o.id, before=before, after=snapshot(o))
        return Response({'offer': offer_json(o)})


class OfferActionView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]
    MOVES = {'pause': (('active',), 'paused'), 'resume': (('paused',), 'active'), 'end': (('active', 'paused', 'pending', 'rejected'), 'ended'),
             'approve': (('pending',), 'active'), 'reject': (('pending',), 'rejected')}

    def post(self, request, offer_id, action):
        me = request.user
        reason = str(request.data.get('reason') or '').strip()[:300]
        with transaction.atomic():
            o = UniverinOffer.objects.select_for_update().filter(id=offer_id).first()
            if not o:
                return Response({'error': 'Not found'}, status=404)
            if not may_touch(me, o) or (action in ('approve', 'reject') and not me.is_super_admin):
                return Response({'error': ONLY_SUPER}, status=403)
            allowed, new = self.MOVES.get(action, ((), None))
            if o.status not in allowed:
                return Response({'error': 'This action is not possible now.'}, status=400)
            before = {'status': o.status}
            if action in ('approve', 'reject'):
                if request.data.get('version') != o.updated_at.isoformat():
                    return Response({'error': 'This offer was changed just now. Check it again.'}, status=409)
                if action == 'approve' and o.ends_at <= timezone.now():
                    return Response({'error': 'The end date is over. Ask for new dates.'}, status=400)
                if action == 'reject' and len(reason) < 5:
                    return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
                o.decided_by, o.decided_at, o.decision_note = me.full_name or me.email, timezone.now(), reason
            o.status = new
            if action == 'resume' and not me.is_super_admin:
                wait_again(o)                 # the Super Admin may have been the one who paused it
            o.save()
            audit(request, f'univerin_offer_{action}', entity='univerin_offer', entity_id=o.id, before=before, reason=reason,
                  after={'status': o.status, 'code': o.code})
        return Response({'offer': offer_json(o)})


class OfferOptionsView(AdminView):
    """Towns and food categories to choose from."""
    permission_classes = [AdminPermission.require('promotions.manage')]

    def get(self, request):
        def unique(names):
            seen = {}
            for n in names:
                n = ' '.join((n or '').split())
                if n:
                    seen.setdefault(n.lower(), n)
            return sorted(seen.values(), key=str.lower)
        shops = Vendor.objects.filter(status='approved')
        towns = unique([*Town.objects.values_list('name', flat=True), *shops.values_list('town', flat=True).distinct()])
        return Response({
            'towns': [t for t in towns if request.user.sees_town(t)],
            'categories': unique([*FoodCategory.objects.filter(is_active=True).values_list('name', flat=True),
                                  *Product.objects.filter(vendor__in=shops, is_draft=False).values_list('category', flat=True).distinct()])})


class OfferProductsView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response({'products': []})
        rows = (Product.objects.filter(Q(name__icontains=q) | Q(vendor__shop_name__icontains=q), vendor__status='approved', is_draft=False)
                .select_related('vendor').order_by('name'))
        towns = allowed_towns(request.user)
        if towns is not None:
            rows = rows.filter(town_q('vendor__town', towns))
        rows = rows[:30]
        return Response({'products': [{'id': str(p.id), 'name': p.name, 'shop': p.vendor.shop_name} for p in rows]})


class OfferPreviewView(AdminView):
    """The loss warning while the form is being filled."""
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request):
        try:
            f = read_money_rules(request.data)
        except CouponError:
            return Response({'loss_note': ''})
        return Response({'loss_note': loss_note(**{('value' if k == 'discount_value' else k): v for k, v in f.items()})})
