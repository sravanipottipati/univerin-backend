"""Coupon APIs for the seller app and the buyer app."""
import re
from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime, parse_date, parse_time
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import LIFETIME_YEAR, CouponClaim, CouponRedemption, RestaurantCoupon, UniverinOffer
from .service import (QR_PREFIX, CouponError, check, claim, find_claim, in_time_window, is_live, money, parse_amount,
                      policy, redeem, remaining, reverse)

REVERSE_WINDOW = timedelta(minutes=30)
DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def coupon_json(c, stats=False):
    out = {'id': str(c.id), 'vendor_id': str(c.vendor_id), 'shop_name': c.vendor.shop_name, 'name': c.name, 'code': c.code,
           'description': c.description, 'terms': c.terms, 'discount_type': c.discount_type,
           'discount_value': str(money(c.discount_value)), 'min_bill': str(money(c.min_bill)),
           'max_discount': c.max_discount and str(money(c.max_discount)), 'channel': c.channel,
           'starts_at': c.starts_at.isoformat(), 'ends_at': c.ends_at.isoformat(), 'lifetime': c.lifetime, 'days': c.days,
           'days_label': ', '.join(DAY_NAMES[d] for d in c.days) if c.days else 'Every day',
           'start_time': c.start_time and c.start_time.strftime('%H:%M'), 'end_time': c.end_time and c.end_time.strftime('%H:%M'),
           'total_quantity': c.total_quantity, 'per_customer_limit': c.per_customer_limit, 'first_time_only': c.first_time_only,
           'funding': c.funding, 'status': c.status, 'review_note': c.review_note, 'live': is_live(c),
           'headline': headline(c)}
    if stats:
        r = CouponRedemption.objects.filter(coupon=c, reversed_at__isnull=True).aggregate(
            n=Count('id'), spend=Sum('discount_amount'), bills=Sum('bill_amount'))
        out.update({'claims': c.claims.count(), 'used': r['n'] or 0, 'remaining': remaining(c),
                    'discount_given': str(money(r['spend'] or 0)), 'bills': str(money(r['bills'] or 0))})
    return out


def headline(c):
    if c.discount_type == 'percent':
        h = f'{c.discount_value.normalize():f}% off'
        if c.max_discount:
            h += f' up to ₹{c.max_discount:.0f}'
    else:
        h = f'₹{c.discount_value:.0f} off'
    if c.min_bill:
        h += f' on bills above ₹{c.min_bill:.0f}'
    return h


def seller_shop(request):
    if request.user.user_type != 'vendor':
        return None
    return getattr(request.user, 'vendor', None)


def read_coupon(data, c=None):
    """Validate the seller's form; returns a dict of fields or raises CouponError."""
    pol = policy()
    f = {}
    name = (data.get('name') or '').strip()
    if len(name) < 3:
        raise CouponError('Give the offer a name.')
    f['name'] = name[:80]
    code = re.sub(r'[^A-Z0-9]', '', (data.get('code') or '').upper())
    if not 4 <= len(code) <= 20:
        raise CouponError('Coupon code: 4 to 20 letters or numbers.')
    if (RestaurantCoupon.objects.filter(code=code).exclude(pk=c.pk if c else None).exists()
            or UniverinOffer.objects.filter(code=code).exists()):
        raise CouponError('This coupon code is already used. Choose another.')
    f['code'] = code
    f['description'] = (data.get('description') or '').strip()[:300]
    f['terms'] = (data.get('terms') or '').strip()[:2000]
    t = data.get('discount_type')
    if t not in ('percent', 'flat'):
        raise CouponError('Choose percentage or fixed amount.')
    f['discount_type'] = t
    v = parse_amount(data.get('discount_value'), 'Discount')
    if v <= 0:
        raise CouponError('Discount must be more than 0.')
    if t == 'percent' and v > pol['max_percent']:
        raise CouponError(f"Percentage discount can be at most {pol['max_percent']:.0f}%.")
    if t == 'flat' and v > pol['max_flat']:
        raise CouponError(f"Fixed discount can be at most ₹{pol['max_flat']:.0f}.")
    f['discount_value'] = v
    f['min_bill'] = parse_amount(data.get('min_bill') or 0, 'Minimum bill')
    md = data.get('max_discount')
    f['max_discount'] = parse_amount(md, 'Maximum discount') if md not in (None, '') else None
    if t == 'flat' and f['min_bill'] and v > f['min_bill']:
        raise CouponError('The discount cannot be more than the minimum bill.')
    ch = data.get('channel') or 'dine_in'
    if ch not in ('dine_in', 'online', 'both'):
        raise CouponError('Choose dine-in, online orders or both.')
    f['channel'] = ch
    tz = timezone.get_current_timezone()

    def when(raw, end=False):
        d = parse_datetime(raw or '') if raw and 'T' in str(raw) else None
        if d is None and raw:
            day = parse_date(raw)
            if day:
                from datetime import datetime, time
                d = datetime.combine(day + (timedelta(days=1) if end else timedelta()), time.min, tz)
        if d is not None and timezone.is_naive(d):
            d = timezone.make_aware(d, tz)
        return d
    f['starts_at'] = when(data.get('starts_at')) or timezone.now()
    lifetime = data.get('lifetime') in (True, 'true', 'True', 1, '1')
    f['ends_at'] = when(f'{LIFETIME_YEAR}-06-30' if lifetime else data.get('ends_at'), end=True)
    if not f['ends_at'] or f['ends_at'] <= f['starts_at']:
        raise CouponError('Choose an end date after the start date.')
    if not lifetime and f['ends_at'] - f['starts_at'] > timedelta(days=366):
        raise CouponError('An offer can run for at most one year. Choose Lifetime for no end date.')
    days = data.get('days') or []
    if not isinstance(days, list) or any(not isinstance(d, int) or not 0 <= d <= 6 for d in days):
        raise CouponError('Days must be Monday to Sunday.')
    f['days'] = sorted(set(days))
    st, et = data.get('start_time'), data.get('end_time')
    f['start_time'] = parse_time(st) if st else None
    f['end_time'] = parse_time(et) if et else None
    if bool(f['start_time']) != bool(f['end_time']):
        raise CouponError('Give both a start and an end time, or neither.')
    q = data.get('total_quantity')
    f['total_quantity'] = int(q) if q not in (None, '') else None
    if f['total_quantity'] is not None and not 1 <= f['total_quantity'] <= 100000:
        raise CouponError('Total coupons must be between 1 and 100000.')
    try:
        f['per_customer_limit'] = int(data.get('per_customer_limit') or 1)
    except (TypeError, ValueError):
        raise CouponError('Uses per customer must be a number.')
    if not 1 <= f['per_customer_limit'] <= 50:
        raise CouponError('Uses per customer must be between 1 and 50.')
    f['first_time_only'] = bool(data.get('first_time_only'))
    return f


class SellerCouponsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        shop = seller_shop(request)
        if not shop:
            return Response({'error': 'Only restaurants can manage coupons.'}, status=403)
        rows = RestaurantCoupon.objects.filter(vendor=shop).select_related('vendor')
        return Response({'coupons': [coupon_json(c, stats=True) for c in rows], 'policy': {
            'approval_required': policy()['approval_required'], 'max_percent': str(policy()['max_percent']),
            'max_flat': str(policy()['max_flat'])}})

    def post(self, request):
        shop = seller_shop(request)
        if not shop:
            return Response({'error': 'Only restaurants can manage coupons.'}, status=403)
        if shop.status != 'approved':
            return Response({'error': 'Your shop must be approved before creating offers.'}, status=400)
        try:
            f = read_coupon(request.data)
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        c = RestaurantCoupon.objects.create(vendor=shop, status='pending' if policy()['approval_required'] else 'active', **f)
        return Response({'coupon': coupon_json(c, stats=True)}, status=201)


class SellerCouponDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, coupon_id):
        shop = seller_shop(request)
        c = RestaurantCoupon.objects.filter(id=coupon_id, vendor=shop).first() if shop else None
        if not c:
            return Response({'error': 'Not found'}, status=404)
        if c.status in ('suspended', 'ended'):
            return Response({'error': 'This offer can no longer be changed.'}, status=400)
        used = CouponRedemption.objects.filter(coupon=c).exists()
        try:
            if used:
                # Once people have used it, only the wording, end date and quantity can change.
                f = {'description': (request.data.get('description', c.description) or '')[:300],
                     'terms': (request.data.get('terms', c.terms) or '')[:2000]}
                full = read_coupon({**coupon_json(c), **request.data}, c)
                if full['ends_at'] < c.ends_at and full['ends_at'] < timezone.now():
                    raise CouponError('Use "End offer" to stop it now.')
                f['ends_at'] = full['ends_at']
                if full['total_quantity'] is not None and full['total_quantity'] < CouponRedemption.objects.filter(coupon=c, reversed_at__isnull=True).count():
                    raise CouponError('Total coupons cannot be less than the number already used.')
                f['total_quantity'] = full['total_quantity']
            else:
                f = read_coupon({**coupon_json(c), **request.data}, c)
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        for k, v in f.items():
            setattr(c, k, v)
        # A rejected offer that is edited goes back for approval; big changes need approval again.
        if not used and (c.status == 'rejected' or (c.status == 'active' and policy()['approval_required'])):
            c.status, c.review_note = 'pending', ''
        c.save()
        return Response({'coupon': coupon_json(c, stats=True)})


class SellerCouponActionView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, coupon_id, action):
        shop = seller_shop(request)
        c = RestaurantCoupon.objects.filter(id=coupon_id, vendor=shop).first() if shop else None
        if not c:
            return Response({'error': 'Not found'}, status=404)
        if action == 'pause' and c.status == 'active':
            c.status = 'paused'
        elif action == 'resume' and c.status == 'paused':
            c.status = 'active'
        elif action == 'end' and c.status in ('active', 'paused', 'pending'):
            c.status = 'ended'
            c.ends_at = min(c.ends_at, timezone.now())
        else:
            return Response({'error': 'This action is not possible now.'}, status=400)
        c.save(update_fields=['status', 'ends_at', 'updated_at'])
        return Response({'coupon': coupon_json(c, stats=True)})


def preview(cl, bill):
    c = cl.coupon
    return {'coupon': c.name, 'headline': headline(c), 'customer': cl.buyer.full_name or 'Customer',
            'code': cl.short_code, 'bill': str(bill)}


class SellerVerifyView(APIView):
    """Check a scanned/typed coupon and show the discount, without using it."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        shop = seller_shop(request)
        if not shop:
            return Response({'error': 'Only restaurants can verify coupons.'}, status=403)
        from users.ratelimit import blocked, hit
        key = f'coupon:guess:{shop.id}'
        if blocked(key, 20):
            return Response({'ok': False, 'error': 'Too many wrong codes. Try again in 15 minutes.'}, status=429)
        try:
            bill = parse_amount(request.data.get('bill_amount'), 'Bill amount')
            try:
                cl = find_claim(shop, request.data.get('code'))
            except CouponError:
                hit(key)   # unknown or other restaurant's code: count towards the limit
                raise
            discount = check(cl, bill)
        except CouponError as e:
            return Response({'ok': False, 'error': str(e)}, status=400)
        return Response({'ok': True, **preview(cl, bill), 'discount': str(discount), 'to_pay': str(bill - discount)})


class SellerRedeemView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        shop = seller_shop(request)
        if not shop:
            return Response({'error': 'Only restaurants can redeem coupons.'}, status=403)
        from users.ratelimit import blocked
        if blocked(f'coupon:guess:{shop.id}', 20):
            return Response({'ok': False, 'error': 'Too many wrong codes. Try again in 15 minutes.'}, status=429)
        try:
            bill = parse_amount(request.data.get('bill_amount'), 'Bill amount')
            if bill <= 0:
                raise CouponError('Enter the bill amount.')
            r, created = redeem(shop, request.user, request.data.get('code'), bill, (request.data.get('request_id') or '').strip())
        except CouponError as e:
            return Response({'ok': False, 'error': str(e)}, status=400)
        return Response({'ok': True, 'repeat': not created, 'redemption': redemption_json(r)})


def redemption_json(r):
    return {'id': r.id, 'coupon': r.coupon.name, 'code': r.claim.short_code, 'customer': r.buyer.full_name,
            'bill': str(r.bill_amount), 'discount': str(r.discount_amount), 'to_pay': str(r.bill_amount - r.discount_amount),
            'redeemed_at': r.redeemed_at.isoformat(), 'reversed': bool(r.reversed_at), 'reverse_reason': r.reverse_reason,
            'can_reverse': not r.reversed_at and timezone.now() - r.redeemed_at <= REVERSE_WINDOW}


class SellerRedemptionsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        shop = seller_shop(request)
        if not shop:
            return Response({'error': 'Only restaurants can see redemptions.'}, status=403)
        rows = CouponRedemption.objects.filter(vendor=shop).select_related('coupon', 'claim', 'buyer')[:200]
        return Response({'redemptions': [redemption_json(r) for r in rows]})


class SellerReverseView(APIView):
    """A restaurant can undo its own redemption within 30 minutes (e.g. wrong bill)."""
    permission_classes = [IsAuthenticated]

    def post(self, request, redemption_id):
        shop = seller_shop(request)
        r = CouponRedemption.objects.filter(id=redemption_id, vendor=shop).first() if shop else None
        if not r:
            return Response({'error': 'Not found'}, status=404)
        if timezone.now() - r.redeemed_at > REVERSE_WINDOW:
            return Response({'error': 'Only UNIVERIN support can undo this now (more than 30 minutes).'}, status=400)
        try:
            r = reverse(r, f'Restaurant: {request.user.full_name}', request.data.get('reason'))
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        return Response({'redemption': redemption_json(r)})


# ── Buyer ──────────────────────────────────────────────────────────────────
def claim_json(cl):
    c = cl.coupon
    expired = timezone.now() >= c.ends_at or c.status in ('ended', 'suspended')
    state = 'used' if cl.status == 'redeemed' else 'expired' if expired or cl.status == 'cancelled' else 'ready'
    return {'id': cl.id, 'state': state, 'qr': f'{QR_PREFIX}{cl.token}' if state == 'ready' else None,
            'code': cl.short_code, 'claimed_at': cl.claimed_at.isoformat(), 'coupon': coupon_json(c),
            'valid_now': state == 'ready' and is_live(c) and in_time_window(c)}


class ShopOffersView(APIView):
    """Live dine-in offers of one restaurant (shown on the shop page)."""
    permission_classes = [IsAuthenticated]

    def get(self, request, vendor_id):
        now = timezone.now()
        rows = (RestaurantCoupon.objects.filter(vendor_id=vendor_id, status='active', starts_at__lte=now, ends_at__gt=now,
                                             channel__in=('dine_in', 'both'))
                .select_related('vendor'))
        mine = set(CouponClaim.objects.filter(buyer=request.user, coupon__in=rows, status='active').values_list('coupon_id', flat=True))
        out = []
        for c in rows:
            left = remaining(c)
            if left is not None and left <= 0:
                continue
            out.append({**coupon_json(c), 'claimed': c.id in mine, 'remaining': left})
        return Response({'offers': out, 'univerin_offers': self.univerin_offers(request, vendor_id)})

    @staticmethod
    def univerin_offers(request, vendor_id):
        """Offers UNIVERIN pays for; they work only with the new billing."""
        from billing.config import billing_v2_enabled
        from vendors.models import Vendor
        from . import univerin
        vendor = Vendor.objects.filter(pk=vendor_id).first() if billing_v2_enabled(request.user) else None
        if not vendor:
            return []
        return [{'id': str(o.id), 'code': o.code, 'name': o.name, 'headline': univerin.headline(o),
                 'ends_at': o.ends_at.isoformat(), 'lifetime': o.lifetime}
                for o in univerin.live_for(vendor, request.user)]


class ClaimView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, coupon_id):
        c = RestaurantCoupon.objects.filter(id=coupon_id).select_related('vendor').first()
        if not c:
            return Response({'error': 'Offer not found.'}, status=404)
        try:
            cl = claim(c, request.user)
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        return Response({'claim': claim_json(cl)})


class MyCouponsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = CouponClaim.objects.filter(buyer=request.user).select_related('coupon__vendor')[:100]
        items = [claim_json(cl) for cl in rows]
        order = {'ready': 0, 'used': 1, 'expired': 2}
        items.sort(key=lambda x: order[x['state']])
        return Response({'coupons': items})


class MyRewardsView(APIView):
    """GET ?town=Rajampet: the buyer's progress, rewards ready to use, and past ones."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .rewards import for_buyer
        return Response(for_buyer(request.user, request.query_params.get('town', '')))


class FriendCodeView(APIView):
    """POST {code}: a new buyer types the code of the friend who invited them."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .invites import enter_code
        try:
            enter_code(request.user, request.data.get('code'))
        except CouponError as e:
            return Response({'error': str(e), 'reason': getattr(e, 'reason', '')}, status=400)
        return Response({'ok': True})


class BirthdayView(APIView):
    """POST {day, month}: saved once. The year is never asked."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .birthdays import save
        try:
            save(request.user, request.data.get('day'), request.data.get('month'))
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        return Response({'ok': True})
