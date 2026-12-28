"""Rider referral (founder, 28 Dec 2026: "Onboarding referral amount ... delivery partners").

Founder's Delivery Partner Rewards Guide: Rs 200 when the referred rider completes 20 valid deliveries, plus
another Rs 300 at 50 valid deliveries; maximum Rs 500 per referred rider.

A rider shares their code. A new rider enters it within 14 days of joining and before their first delivery.
Each step is paid when the new rider is approved, has the security deposit paid or excused, and has reached
that many delivered orders; the reward goes into the next partner settlement on its own line. A rider cannot
use their own code, a number counts only once, and a code can bring at most 20 riders a month ("referral
manipulation is not allowed"). Behind RIDER_REFERRAL_ENABLED / RIDER_REFERRAL_TEST_PHONES. The plan can be
changed by a Super Admin (AdminSetting 'rider-referral-plan'); riders who already used a code keep their plan.
"""
import secrets
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import RiderReferral, RiderReferralCode

ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
JOIN_DAYS = 14
MONTHLY_CAP = 20
DEFAULT_PLAN = [{'at': 20, 'amount': '200'}, {'at': 50, 'amount': '300'}]
MAX_PER_RIDER = Decimal('500')
PLAN_KEY = 'rider-referral-plan'


def enabled_for(user):
    if getattr(settings, 'RIDER_REFERRAL_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'RIDER_REFERRAL_TEST_PHONES', ()))


def current_plan():
    """The referral steps, lowest first; the founder's plan unless a Super Admin saved another."""
    try:
        from adminpanel.models import AdminSetting
        row = AdminSetting.objects.filter(key=PLAN_KEY).first()
        steps = (row.value or {}).get('steps') if row else None
        steps = [{'at': int(x['at']), 'amount': str(Decimal(str(x['amount'])).quantize(Decimal('0.01')))} for x in steps or []]
        steps = sorted((x for x in steps if x['at'] > 0 and Decimal(x['amount']) > 0), key=lambda x: x['at'])
        if steps and sum(Decimal(x['amount']) for x in steps) <= MAX_PER_RIDER:
            return steps
    except Exception:
        pass
    return [{'at': x['at'], 'amount': str(Decimal(x['amount']).quantize(Decimal('0.01')))} for x in DEFAULT_PLAN]


def plan_total(plan):
    return sum((Decimal(str(x['amount'])) for x in plan), Decimal('0')).quantize(Decimal('0.01'))


def partner_of(user):
    """Always read fresh: approval and joining date must never come from an old copy."""
    from .models import DeliveryPartner
    return DeliveryPartner.objects.filter(user_id=user.pk).first()


def code_for(user):
    row = RiderReferralCode.objects.filter(user=user).first()
    while row is None:
        try:
            row = RiderReferralCode.objects.create(user=user, code=''.join(secrets.choice(ALPHABET) for _ in range(6)))
        except IntegrityError:
            row = RiderReferralCode.objects.filter(user=user).first()
    return row.code


def delivered_count(user):
    from orders.models import Order
    return Order.objects.filter(delivery_partner=user, status='delivered').count()


def deposit_ok(user):
    try:
        from deposits import rules
        return (not rules.applies(user)) or rules.status_of(user) in ('paid', 'waived')
    except Exception:
        return True


def apply_code(user, code):
    """The new rider enters a code. Returns the RiderReferral or raises ValueError with words to show."""
    code = ''.join(str(code or '').upper().split())
    if not code:
        raise ValueError('Please enter the code.')
    dp = partner_of(user)
    if user.user_type != 'delivery_partner' or dp is None:
        raise ValueError('Only delivery partners can use a rider code.')
    if RiderReferral.objects.filter(referred=user).exists():
        raise ValueError('You have already used a code.')
    if timezone.now() - (dp.created_at or timezone.now()) > timedelta(days=JOIN_DAYS) or delivered_count(user) > 0:
        raise ValueError(f'A code can be used only in your first {JOIN_DAYS} days, before your first delivery.')
    owner = RiderReferralCode.objects.select_related('user').filter(code=code).first()
    if owner is None:
        raise ValueError('This code is not valid. Please check it.')
    if owner.user_id == user.id:
        raise ValueError('You cannot use your own code.')
    month = timezone.now() - timedelta(days=30)
    if RiderReferral.objects.filter(referrer=owner.user, created_at__gte=month).count() >= MONTHLY_CAP:
        raise ValueError('This code has been used too many times this month.')
    try:
        with transaction.atomic():
            return RiderReferral.objects.create(referrer=owner.user, referred=user, plan=current_plan())
    except IntegrityError:
        raise ValueError('You have already used a code.')


def check_reward(referred_user):
    """Called after each delivery: pays every step the new rider has now reached, once. Returns the amount paid."""
    from billing.models import PartnerReward
    ref = RiderReferral.objects.filter(referred=referred_user, status='waiting').select_related('referrer').first()
    if ref is None:
        return Decimal('0')
    dp = partner_of(referred_user)
    if dp is None or dp.status != 'approved' or not deposit_ok(referred_user):
        return Decimal('0')
    done = delivered_count(referred_user)
    reached = sum(1 for x in ref.plan if done >= int(x['at']))
    paid = Decimal('0')
    with transaction.atomic():
        ref = RiderReferral.objects.select_for_update().get(pk=ref.pk)
        for n in range(ref.paid_steps, reached):
            step = ref.plan[n]
            amount = Decimal(str(step['amount']))
            _, made = PartnerReward.objects.get_or_create(event_id=f'referral:{ref.pk}:{step["at"]}', defaults={
                'partner': ref.referrer, 'kind': 'referral', 'town': ref.referrer.town or '', 'day': timezone.localdate(),
                'deliveries': done, 'amount': amount, 'status': 'approved',
                'detail': {'referred': str(referred_user.pk), 'step': step}})
            if made:
                paid += amount
        if reached > ref.paid_steps:
            ref.paid_steps = reached
            ref.status = 'done' if reached >= len(ref.plan) else 'waiting'
            ref.save(update_fields=['paid_steps', 'status'])
    if paid:
        try:
            from orders.views import create_notification
            create_notification(user=ref.referrer, notif_type='settlement', title='Referral reward',
                                message=f'{_mask(referred_user.full_name)} finished {done} deliveries. You earned ₹{paid:.0f}, '
                                        f'paid with your next payment.')
        except Exception:
            pass
    return paid


def _mask(name):
    name = (name or 'Rider').strip()
    return name.split()[0] if name else 'Rider'


class ReferralView(APIView):
    """GET /api/dp/referral/ -> my code, the reward rule, the riders I brought, and the code I used."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.user_type != 'delivery_partner' or not enabled_for(user):
            return Response({'enabled': False})
        mine = RiderReferral.objects.filter(referrer=user).select_related('referred').order_by('-created_at')[:50]
        used = RiderReferral.objects.filter(referred=user).first()
        dp = partner_of(user)
        can_enter = used is None and dp is not None and delivered_count(user) == 0 and \
            timezone.now() - (dp.created_at or timezone.now()) <= timedelta(days=JOIN_DAYS)
        return Response({
            'enabled': True, 'code': code_for(user), 'plan': current_plan(), 'max': str(plan_total(current_plan())),
            'can_enter_code': can_enter, 'used_code': bool(used),
            'riders': [{'name': _mask(r.referred.full_name), 'done': delivered_count(r.referred), 'plan': r.plan,
                        'paid_steps': r.paid_steps, 'status': r.status,
                        'earned': str(plan_total(r.plan[:r.paid_steps]))} for r in mine],
            'earned': str(sum((plan_total(r.plan[:r.paid_steps]) for r in mine), Decimal('0.00'))),
        })


class ApplyReferralView(APIView):
    """POST /api/dp/referral/apply/ {"code": "AB12CD"}"""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from deposits.rules import apply_coupon, find_coupon
        if find_coupon(request.data.get('code')):
            # The founder's deposit code typed in the same box (28 Dec 2026): free month, then parts.
            try:
                acc = apply_coupon(request.user, request.data.get('code'))
            except ValueError as exc:
                return Response({'error': str(exc)}, status=400)
            return Response({'ok': True, 'referrer': 'UNIVERIN', 'deposit_plan': True,
                             'message': f'No deposit until {timezone.localtime(acc.plan_starts_at):%d %b}. Then {acc.plan_parts} parts.'})
        if not enabled_for(request.user):
            return Response({'error': 'Rider referral is not open yet.'}, status=403)
        try:
            ref = apply_code(request.user, request.data.get('code'))
        except ValueError as exc:
            return Response({'error': str(exc)}, status=400)
        return Response({'ok': True, 'referrer': _mask(ref.referrer.full_name), 'plan': ref.plan})


class MonthStatusView(APIView):
    """GET /api/dp/month/ -> this month's Silver / Gold progress (Rewards Guide, 28 Dec 2026)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'enabled': False})
        from billing.monthly import month_progress
        return Response(month_progress(request.user))
