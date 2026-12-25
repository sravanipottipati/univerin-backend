"""Security deposit in the admin website, Phase 1 (founder's document v2.0): the amount setting and the list of
riders with their deposit. Coupons, loss cases, refunds and reports come in later phases."""
from decimal import Decimal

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
        qs = DepositAccount.objects.select_related('partner').order_by('-updated_at')
        rows = []
        for a in qs[:500]:
            if towns is not None and not request.user.sees_town(a.town or a.partner.town or ''):
                continue
            rows.append({'partner': a.partner.full_name, 'phone': a.partner.phone_number, 'town': a.town,
                         'status': status_of(a), 'required': money(a.required_amount), 'balance': money(a.balance),
                         'collected': money(a.collected), 'updated_at': a.updated_at.isoformat()})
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
