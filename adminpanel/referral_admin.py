"""Rider referrals in the admin website (28 Dec 2026): who brought whom, progress, rewards; the plan (Super Admin)."""
from decimal import Decimal

from django.conf import settings
from rest_framework.response import Response

from delivery_partner.models import RiderReferral
from delivery_partner.referral import MAX_PER_RIDER, PLAN_KEY, current_plan, delivered_count, plan_total

from .auth import AdminPermission, audit
from .dashboard import money
from .models import AdminSetting
from .views import AdminView


class RiderReferralsView(AdminView):
    permission_classes = [AdminPermission.require('partners.view')]

    def get(self, request):
        rows = []
        for r in RiderReferral.objects.select_related('referrer', 'referred').order_by('-created_at')[:500]:
            town = r.referred.town or r.referrer.town or ''
            if not request.user.sees_town(town):
                continue
            rows.append({'referrer': r.referrer.full_name, 'referrer_phone': r.referrer.phone_number,
                         'referred': r.referred.full_name, 'referred_phone': r.referred.phone_number, 'town': town,
                         'deliveries': delivered_count(r.referred), 'steps': r.plan, 'paid_steps': r.paid_steps,
                         'paid': money(plan_total(r.plan[:r.paid_steps])), 'status': r.status, 'created_at': r.created_at.isoformat()})
        return Response({'plan': current_plan(), 'max': money(MAX_PER_RIDER), 'rows': rows,
                         'switch': {'everyone': bool(getattr(settings, 'RIDER_REFERRAL_ENABLED', False)),
                                    'test_phones': len(getattr(settings, 'RIDER_REFERRAL_TEST_PHONES', ()))},
                         'can_change_plan': request.user.role.key == 'super_admin'})


class RiderReferralPlanView(AdminView):
    """Super Admin only. Riders who already used a code keep the plan they joined with."""
    permission_classes = [AdminPermission.require('partners.manage')]

    def post(self, request):
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only the Super Admin can change the referral plan.'}, status=403)
        try:
            steps = sorted(({'at': int(x['at']), 'amount': str(Decimal(str(x['amount'])).quantize(Decimal('1')))}
                            for x in request.data.get('steps') or []), key=lambda x: x['at'])
        except Exception:
            return Response({'error': 'Each step needs deliveries and an amount, for example 20 and 200.'}, status=400)
        if not 1 <= len(steps) <= 3 or any(x['at'] < 1 or x['at'] > 500 or Decimal(x['amount']) <= 0 for x in steps) \
                or len({x['at'] for x in steps}) != len(steps):
            return Response({'error': 'Use 1 to 3 steps, each with a different number of deliveries and an amount above ₹0.'}, status=400)
        if plan_total(steps) > MAX_PER_RIDER:
            return Response({'error': f'The total per rider can be at most ₹{MAX_PER_RIDER:.0f}.'}, status=400)
        before = current_plan()
        AdminSetting.objects.update_or_create(key=PLAN_KEY, defaults={'value': {'steps': steps}, 'updated_by': request.user})
        audit(request, 'rider_referral_plan_changed', entity='setting', entity_id=PLAN_KEY, before={'steps': before}, after={'steps': steps},
              reason=' + '.join(f'₹{x["amount"]} at {x["at"]}' for x in steps))
        return Response({'ok': True, 'plan': steps})
