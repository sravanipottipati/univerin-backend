"""Super Admin view of restaurant coupons (founder's addendum A)."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.response import Response

from offers.models import CouponRedemption, RestaurantCoupon
from offers.service import APPROVAL_KEY, CouponError, policy, reverse
from offers.views import coupon_json

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money, town_q
from .models import AdminSetting
from .views import AdminView


def scoped(me):
    qs = RestaurantCoupon.objects.select_related('vendor')
    towns = allowed_towns(me)
    return qs if towns is None else qs.filter(town_q('vendor__town', towns))


class CouponsAdminView(AdminView):
    permission_classes = [AdminPermission.require('restaurants.view')]

    def get(self, request):
        me = request.user
        status = request.query_params.get('status') or ''
        qs = scoped(me)
        counts = dict(qs.values_list('status').annotate(n=Count('id')).values_list('status', 'n'))
        rows = (qs.filter(status=status) if status else qs)[:200]
        reds = CouponRedemption.objects.filter(coupon__in=scoped(me))
        since = timezone.now() - timedelta(days=30)
        live = reds.filter(reversed_at__isnull=True, redeemed_at__gte=since)
        agg = live.aggregate(n=Count('id'), discount=Sum('discount_amount'), rest=Sum('restaurant_funded'),
                             uni=Sum('univerin_funded'), bills=Sum('bill_amount'))
        # Suspicious: a buyer with 3+ redemptions in 24 hours, or many reversals.
        day = timezone.now() - timedelta(hours=24)
        heavy = (reds.filter(redeemed_at__gte=day, reversed_at__isnull=True).values('buyer__full_name', 'buyer__phone_number')
                 .annotate(n=Count('id')).filter(n__gte=3))
        reversed_n = reds.filter(reversed_at__gte=since).count()
        return Response({
            'counts': counts,
            'coupons': [{**coupon_json(c, stats=True), 'town': c.vendor.town} for c in rows],
            'last_30_days': {'redemptions': agg['n'] or 0, 'discount': money(agg['discount']), 'restaurant_funded': money(agg['rest']),
                             'univerin_funded': money(agg['uni']), 'bills': money(agg['bills']), 'reversed': reversed_n},
            'suspicious': [{'buyer': h['buyer__full_name'], 'phone': h['buyer__phone_number'], 'redemptions_24h': h['n']} for h in heavy],
            'recent': [{'id': r.id, 'coupon': r.coupon.name, 'shop': r.vendor.shop_name, 'customer': r.buyer.full_name,
                        'bill': str(r.bill_amount), 'discount': str(r.discount_amount), 'at': r.redeemed_at.isoformat(),
                        'reversed': bool(r.reversed_at), 'reverse_reason': r.reverse_reason}
                       for r in reds.select_related('coupon', 'vendor', 'buyer')[:50]],
            'can_manage': me.can('promotions.manage'), 'is_super_admin': me.is_super_admin,
            'policy': {k: str(v) if not isinstance(v, bool) else v for k, v in policy().items()},
            'note': 'Dine-in bills are paid to the restaurant directly, so dine-in discounts are not part of delivery settlements.'})


class CouponAdminActionView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request, coupon_id, action):
        me = request.user
        c = scoped(me).filter(id=coupon_id).first()
        if not c:
            return Response({'error': 'Not found'}, status=404)
        reason = (request.data.get('reason') or '').strip()
        before = {'status': c.status, 'funding': c.funding}
        if action == 'approve' and c.status == 'pending':
            c.status = 'active'
        elif action == 'reject' and c.status == 'pending':
            c.status = 'rejected'
        elif action == 'suspend' and c.status in ('active', 'paused', 'pending'):
            c.status = 'suspended'
        elif action == 'reinstate' and c.status == 'suspended':
            c.status = 'active'
        elif action == 'funding':
            if not me.is_super_admin:
                return Response({'error': 'Only the Super Admin can change who pays for an offer.'}, status=403)
            f = request.data.get('funding')
            if f not in dict(RestaurantCoupon.FUNDING):
                return Response({'error': 'Choose restaurant, UNIVERIN or shared.'}, status=400)
            try:
                share = Decimal(str(request.data.get('univerin_share_pct') or 0))
            except Exception:
                share = Decimal('-1')
            if f == 'shared' and not 0 < share < 100:
                return Response({'error': 'For shared offers, give UNIVERIN\'s share between 1% and 99%.'}, status=400)
            c.funding, c.univerin_share_pct = f, share if f == 'shared' else Decimal('0')
        else:
            return Response({'error': 'This action is not possible now.'}, status=400)
        if action in ('reject', 'suspend') and len(reason) < 5:
            return Response({'error': 'Write a reason (at least 5 characters). The restaurant will see it.'}, status=400)
        if action != 'funding':
            c.review_note, c.reviewed_by, c.reviewed_at = reason[:300], me.full_name or me.email, timezone.now()
        c.save()
        audit(request, f'coupon_{action}', entity='coupon', entity_id=c.id, reason=reason, before=before,
              after={'status': c.status, 'funding': c.funding, 'code': c.code, 'shop': c.vendor.shop_name})
        return Response({'coupon': {**coupon_json(c, stats=True), 'town': c.vendor.town}})


class CouponRedemptionReverseView(AdminView):
    permission_classes = [AdminPermission.require('promotions.manage')]

    def post(self, request, redemption_id):
        r = CouponRedemption.objects.filter(id=redemption_id, coupon__in=scoped(request.user)).select_related('coupon', 'vendor').first()
        if not r:
            return Response({'error': 'Not found'}, status=404)
        try:
            reverse(r, f'UNIVERIN: {request.user.full_name or request.user.email}', request.data.get('reason'))
        except CouponError as e:
            return Response({'error': str(e)}, status=400)
        audit(request, 'coupon_redemption_reversed', entity='coupon', entity_id=r.coupon_id,
              reason=request.data.get('reason'), after={'redemption': r.id, 'shop': r.vendor.shop_name, 'discount': str(r.discount_amount)})
        return Response({'ok': True})


class CouponPolicyView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        return Response({**{k: str(v) if not isinstance(v, bool) else v for k, v in policy().items()},
                         'editable': request.user.is_super_admin})

    def put(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can change coupon rules.'}, status=403)
        try:
            mp, mf = Decimal(str(request.data.get('max_percent'))), Decimal(str(request.data.get('max_flat')))
        except Exception:
            return Response({'error': 'Enter numbers.'}, status=400)
        if not 1 <= mp <= 100 or not 1 <= mf <= 100000:
            return Response({'error': 'Max percentage 1–100, max fixed amount ₹1–₹100000.'}, status=400)
        before = policy()
        value = {'approval_required': bool(request.data.get('approval_required')), 'max_percent': str(mp), 'max_flat': str(mf)}
        AdminSetting.objects.update_or_create(key=APPROVAL_KEY, defaults={'value': value, 'updated_by': request.user})
        audit(request, 'coupon_policy_changed', entity='setting', entity_id=APPROVAL_KEY,
              before={k: str(v) for k, v in before.items()}, after=value)
        return self.get(request)
