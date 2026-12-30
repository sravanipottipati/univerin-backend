"""Rider and webhook endpoints for the security deposit (document section 13).

GET  /api/dp/deposit/                 what the rider owes, status, history; also re-checks a waiting payment
POST /api/dp/deposit/pay/             start a Razorpay payment for the amount due
POST /api/dp/deposit/verify/          after the Razorpay screen: signature check, then the server asks Razorpay
GET  /api/dp/deposit/receipt/<ref>/   PDF receipt of one payment
POST /api/payments/razorpay/webhook/  Razorpay tells us a payment was captured (secret only in Railway)
"""
import hashlib
import hmac
import json
import logging
import os

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import DepositAccount, DepositPayment, DepositTransaction
from .pay import PayProblem, settle, start
from .rules import account_for, amount_due, applies, can_take_orders, status_of

logger = logging.getLogger(__name__)

TEXT = ('This refundable security deposit helps maintain responsible handling of customer orders and delivery operations. '
        'Your deposit is recorded separately in your account. In the event of a verified delivery-related financial loss, '
        'an appropriate adjustment may be made after investigation and an opportunity for you to respond. If your deposit '
        'balance falls below the required amount, you must replenish the shortfall before accepting new orders. The remaining '
        'eligible balance will be refunded after account closure and final reconciliation.')


def line_json(l):
    return {'reference': l.reference, 'kind': l.kind, 'label': l.get_kind_display(), 'amount': str(l.amount),
            'balance_after': str(l.balance_after), 'at': l.created_at.isoformat(), 'description': l.description,
            'receipt': l.kind in (DepositTransaction.COLLECTION, DepositTransaction.REPLENISHMENT)}


def deposit_json(user):
    if not applies(user):
        return {'required': False, 'can_take_orders': True}
    acc = account_for(user)
    # A payment the phone could not finish (network lost): ask Razorpay once more.
    for p in acc.payments.filter(status=DepositPayment.CREATED, created_at__gte=timezone.now() - timezone.timedelta(days=2))[:3]:
        try:
            settle(p)
        except PayProblem:
            pass
    acc.refresh_from_db()
    st = status_of(acc)
    return {'required': True, 'status': st, 'required_amount': str(acc.required_amount), 'balance': str(acc.balance),
            'due': str(amount_due(acc)), 'can_take_orders': can_take_orders(user), 'text': TEXT,
            'waived': st == DepositAccount.WAIVED,
            # Founder's code (28 Dec 2026): free until `plan.free_until`, then parts.
            'plan': plan_json(acc),
            'history': [line_json(l) for l in acc.lines.order_by('-id')[:50]]}


def plan_json(acc):
    if not acc.plan_parts or not acc.plan_starts_at:
        return None
    from .rules import part_amount, plan_next
    nxt = plan_next(acc)
    return {'code': acc.coupon.code if acc.coupon_id else '', 'free_until': acc.plan_starts_at.isoformat(),
            'free_now': timezone.now() < acc.plan_starts_at, 'parts': acc.plan_parts, 'every_days': acc.plan_every_days,
            'part': str(part_amount(acc)), 'next_at': nxt and nxt[0].isoformat(), 'next_amount': nxt and str(nxt[1])}


class DepositCodeView(APIView):
    """POST /api/dp/deposit/code/ {"code": "..."}: the founder's code for a free month, then parts."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not is_rider(request):
            return Response({'error': 'Not a delivery partner account'}, status=403)
        from .rules import apply_coupon
        try:
            apply_coupon(request.user, request.data.get('code'))
        except ValueError as exc:
            return Response({'error': str(exc)}, status=400)
        return Response(deposit_json(request.user))


def is_rider(request):
    return getattr(request.user, 'user_type', '') == 'delivery_partner'


class DepositView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not is_rider(request):
            return Response({'error': 'Not a delivery partner account'}, status=403)
        return Response(deposit_json(request.user))


class DepositPayView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not is_rider(request) or not applies(request.user):
            return Response({'error': 'The security deposit is not open for you now.'}, status=403)
        from users.play_review_otp import is_restricted_review_account
        if is_restricted_review_account(request.user.phone_number):
            return Response({'error': 'Review accounts cannot make real payments.'}, status=403)
        try:
            p = start(request.user)
        except PayProblem as e:
            return Response({'error': str(e)}, status=e.status)
        return Response({'razorpay_order_id': p.razorpay_order_id, 'amount': p.amount_paise, 'currency': 'INR',
                         'key_id': os.environ.get('RAZORPAY_KEY_ID', ''), 'purpose': p.purpose,
                         'name': 'UNIVERIN', 'description': 'Refundable security deposit'})


class DepositVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        d = request.data
        rid, pid, sig = (str(d.get(k) or '') for k in ('razorpay_order_id', 'razorpay_payment_id', 'razorpay_signature'))
        p = DepositPayment.objects.filter(razorpay_order_id=rid, account__partner=request.user).first()
        if not p:
            return Response({'error': 'Payment not found.'}, status=404)
        secret = os.environ.get('RAZORPAY_KEY_SECRET', '')
        good = bool(secret and pid and sig) and hmac.compare_digest(
            hmac.new(secret.encode(), f'{rid}|{pid}'.encode(), hashlib.sha256).hexdigest(), sig)
        if not good:
            return Response({'error': 'Invalid payment signature.'}, status=400)
        try:
            p = settle(p)
        except PayProblem as e:
            return Response({'error': str(e)}, status=e.status)
        if p.status != DepositPayment.PAID:
            return Response({'error': 'Payment is still processing. Do not pay again; this screen will update.', 'pending': True}, status=202)
        return Response(deposit_json(request.user))


class DepositReceiptView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, reference):
        line = DepositTransaction.objects.select_related('account__partner').filter(
            reference=reference, account__partner=request.user,
            kind__in=(DepositTransaction.COLLECTION, DepositTransaction.REPLENISHMENT)).first()
        if not line:
            return Response({'error': 'Receipt not found.'}, status=404)
        from .receipt import receipt_response
        return receipt_response(line)


class RazorpayWebhookView(APIView):
    """Razorpay calls this; the signature proves it. Only deposit orders are handled here for now; others are
    acknowledged and left to their own checks."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        secret = getattr(settings, 'RAZORPAY_WEBHOOK_SECRET', '')
        if not secret:
            return Response({'error': 'Webhook not set up'}, status=503)
        body = request.body
        sig = request.META.get('HTTP_X_RAZORPAY_SIGNATURE', '')
        if not sig or not hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), sig):
            return Response({'error': 'Invalid signature'}, status=400)
        try:
            event = json.loads(body.decode())
            entity = (event.get('payload', {}).get('payment', {}) or {}).get('entity', {}) or {}
            rid = entity.get('order_id') or ((event.get('payload', {}).get('order', {}) or {}).get('entity', {}) or {}).get('id')
        except Exception:
            return Response({'error': 'Bad body'}, status=400)
        p = DepositPayment.objects.filter(razorpay_order_id=rid).first() if rid else None
        if p:
            try:
                settle(p)          # asks Razorpay again; counts the payment once
            except PayProblem:
                return Response({'retry': True}, status=503)   # Razorpay retries later
        elif rid and event.get('event') in ('payment.captured', 'order.paid'):
            # A food order paid but never placed because the buyer's app closed (30 Dec 2026).
            # The order is placed only after Razorpay itself confirms the payment again.
            from orders.payment_views import place_paid_checkout
            try:
                place_paid_checkout(rid)
            except Exception:
                logging.getLogger(__name__).exception('Webhook could not place the paid order %s', rid)
                return Response({'retry': True}, status=503)
        return Response({'ok': True})
