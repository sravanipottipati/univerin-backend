"""Security deposit in the admin website, Phase 1 (founder's document v2.0): the amount setting and the list of
riders with their deposit. Coupons, loss cases, refunds and reports come in later phases."""
from decimal import Decimal

from django.utils import timezone

from django.conf import settings
from rest_framework.response import Response

from deposits.models import DepositAccount
from deposits.rules import AMOUNT_KEY, deposit_amount, status_of

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, money
from .models import AdminSetting
from .views import AdminView


class DepositsView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        towns = allowed_towns(request.user)
        qs = DepositAccount.objects.select_related('partner', 'coupon').order_by('-updated_at')
        rows = []
        for a in qs[:500]:
            if towns is not None and not request.user.sees_town(a.town or a.partner.town or ''):
                continue
            rows.append({'partner': a.partner.full_name, 'phone': a.partner.phone_number, 'town': a.town,
                         'status': status_of(a), 'required': money(a.required_amount), 'balance': money(a.balance),
                         'collected': money(a.collected), 'updated_at': a.updated_at.isoformat(),
                         'code': a.coupon.code if a.coupon_id else '', 'free_until': a.plan_starts_at and a.plan_starts_at.isoformat()})
        return Response({'amount': money(deposit_amount()), 'rows': rows,
                         'switch': {'everyone': bool(getattr(settings, 'DEPOSIT_ENABLED', False)),
                                    'test_phones': len(getattr(settings, 'DEPOSIT_TEST_PHONES', ()))},
                         'can_change_amount': request.user.role.key == 'super_admin'})


class DepositAmountView(AdminView):
    """Super Admin only. Riders who already have a deposit account keep their amount (document section 2)."""
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request):
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only the Super Admin can change the deposit amount.'}, status=403)
        try:
            amount = Decimal(str(request.data.get('amount'))).quantize(Decimal('1'))
        except Exception:
            return Response({'error': 'Enter the amount in rupees, for example 1000.'}, status=400)
        if not Decimal('100') <= amount <= Decimal('10000'):
            return Response({'error': 'The deposit must be between ₹100 and ₹10,000.'}, status=400)
        before = deposit_amount()
        AdminSetting.objects.update_or_create(key=AMOUNT_KEY, defaults={'value': {'amount': str(amount)}, 'updated_by': request.user})
        audit(request, 'deposit_amount_changed', entity='setting', entity_id=AMOUNT_KEY,
              before={'amount': str(before)}, after={'amount': str(amount)}, reason=f'₹{before} → ₹{amount}')
        return Response({'ok': True, 'amount': money(amount)})



def coupon_json(c):
    return {'id': c.id, 'code': c.code, 'name': c.name, 'starts_at': c.starts_at.isoformat(), 'ends_at': c.ends_at.isoformat(),
            'free_days': c.free_days, 'parts': c.parts, 'every_days': c.every_days, 'max_uses': c.max_uses,
            'used': c.accounts.count(), 'is_active': c.is_active, 'live': c.is_active and c.starts_at <= timezone.now() < c.ends_at,
            'created_by': c.created_by}


class DepositCouponsView(AdminView):
    """Founder's codes (28 Dec 2026): no deposit for a month, then parts. Everyone with partners.view sees them;
    only the Super Admin creates or stops them."""
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        from deposits.models import DepositCoupon
        return Response({'codes': [coupon_json(c) for c in DepositCoupon.objects.all()[:100]],
                         'can_manage': request.user.role.key == 'super_admin'})

    def post(self, request):
        from deposits.models import DepositCoupon
        from django.utils.dateparse import parse_datetime
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only the Super Admin can create deposit codes.'}, status=403)
        d = request.data
        code = ''.join(str(d.get('code') or '').upper().split())
        if not (4 <= len(code) <= 20) or not code.isalnum():
            return Response({'error': 'The code must be 4 to 20 letters or numbers, for example RIDER2027.'}, status=400)
        if DepositCoupon.objects.filter(code=code).exists():
            return Response({'error': 'This code already exists.'}, status=400)
        a, b = parse_datetime(str(d.get('starts_at') or '')), parse_datetime(str(d.get('ends_at') or ''))
        if not a or not b or b <= a:
            return Response({'error': 'Give the start and the end of the window (the end after the start).'}, status=400)
        try:
            free, parts, every = int(d.get('free_days', 30)), int(d.get('parts', 5)), int(d.get('every_days', 7))
            max_uses = int(d['max_uses']) if d.get('max_uses') not in (None, '') else None
        except (TypeError, ValueError):
            return Response({'error': 'Days, parts and the limit must be numbers.'}, status=400)
        if not (0 <= free <= 90 and 1 <= parts <= 10 and 1 <= every <= 31) or (max_uses is not None and max_uses < 1):
            return Response({'error': 'Free days 0–90, parts 1–10, a part every 1–31 days.'}, status=400)
        c = DepositCoupon.objects.create(
            code=code, name=str(d.get('name') or '')[:80], starts_at=a if timezone.is_aware(a) else timezone.make_aware(a),
            ends_at=b if timezone.is_aware(b) else timezone.make_aware(b), free_days=free, parts=parts, every_days=every,
            max_uses=max_uses, created_by=request.user.full_name or request.user.email)
        audit(request, 'deposit_code_created', entity='deposit_code', entity_id=c.id, after=coupon_json(c), reason=code)
        return Response({'ok': True, 'code': coupon_json(c)})


class DepositCouponStopView(AdminView):
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request, coupon_id):
        from deposits.models import DepositCoupon
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only the Super Admin can stop deposit codes.'}, status=403)
        c = DepositCoupon.objects.filter(id=coupon_id).first()
        if c is None:
            return Response({'error': 'Not found'}, status=404)
        c.is_active = False
        c.save(update_fields=['is_active'])
        audit(request, 'deposit_code_stopped', entity='deposit_code', entity_id=c.id, reason=c.code)
        return Response({'ok': True, 'code': coupon_json(c)})
