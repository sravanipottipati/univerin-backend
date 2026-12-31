"""Hand an order to another rider (founder, 24 Dec 2026): "order pickup chesaka vehicle problem valana ...
order inkoka rider ki transfer chese option kavali ... next rider OTP tho order transfer accept chesela".

POST   /api/dp/orders/<id>/transfer/   {"reason", "note"}  the rider who has the order: gets a 6-digit code
DELETE /api/dp/orders/<id>/transfer/                      changed their mind
GET    /api/dp/transfer/?code=123456                      the other rider: what they would take over
POST   /api/dp/transfer/  {"code"}                        the other rider takes the order

The code is shown on the first rider's phone and typed in by the second rider standing next to them, so the
food goes hand to hand. The buyer's delivery code does not change. The delivery pay goes to the rider who
delivers. Cash-on-delivery money is collected by the rider who delivers.
"""
import random
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import batching
from .models import Order, OrderTransfer
from .partner_help import short, tell

VALID_MINUTES = 20
ACTIVE = ('accepted', 'arrived_at_shop', 'picked_up', 'arrived_at_buyer')
TRIES_AN_HOUR = 10


def partner_of(user):
    if getattr(user, 'user_type', '') != 'delivery_partner':
        return None
    return getattr(user, 'delivery_partner', None)


def open_transfer(order, now=None):
    now = now or timezone.now()
    return order.transfers.filter(status='open', expires_at__gt=now).first()


def transfer_json(t):
    return {'code': t.code, 'reason': t.reason, 'expires_at': t.expires_at.isoformat(), 'status': t.status,
            'to': t.to_partner.full_name if t.to_partner_id else None}


class OrderTransferView(APIView):
    """The rider who has the order."""
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        order = Order.objects.filter(pk=order_id).first()
        t = order and order.transfers.select_related('to_partner').order_by('-created_at').first()
        if not order or not t or t.from_partner_id != request.user.pk:
            return Response({'transfer': None})
        return Response({'transfer': transfer_json(t), 'still_mine': order.delivery_partner_id == request.user.pk})

    def post(self, request, order_id):
        if not partner_of(request.user):
            return Response({'error': 'Not a delivery partner account'}, status=403)
        reason = request.data.get('reason')
        if reason not in dict(OrderTransfer.REASONS):
            return Response({'error': 'Choose why you cannot finish this order.'}, status=400)
        now = timezone.now()
        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=order_id).first()
            if not order or order.delivery_partner_id != request.user.pk:
                return Response({'error': 'This order is not with you.'}, status=404)
            if order.dp_status not in ACTIVE or order.status in ('cancelled', 'rejected', 'delivered'):
                return Response({'error': 'This order can no longer be handed over.'}, status=409)
            order.transfers.filter(status='open').update(status='cancelled')
            t = OrderTransfer.objects.create(order=order, from_partner=request.user, reason=reason,
                                             note=str(request.data.get('note') or '').strip()[:200], stage=order.dp_status,
                                             code=f'{random.SystemRandom().randint(0, 999999):06d}',
                                             expires_at=now + timedelta(minutes=VALID_MINUTES))
        return Response({'transfer': transfer_json(t)}, status=201)

    def delete(self, request, order_id):
        n = OrderTransfer.objects.filter(order_id=order_id, from_partner=request.user, status='open').update(status='cancelled')
        return Response({'ok': True, 'cancelled': n})


def _tries_key(user):
    return f'transfer-tries:{user.pk}:{timezone.now():%Y%m%d%H}'


def too_many_tries(user):
    """31 Dec 2026: only WRONG codes count (looking up and taking a right code used to count twice)."""
    return cache.get(_tries_key(user), 0) >= TRIES_AN_HOUR


def wrong_try(user):
    key = _tries_key(user)
    cache.set(key, cache.get(key, 0) + 1, 3700)


def find(code, now):
    code = ''.join(ch for ch in str(code or '') if ch.isdigit())
    if len(code) != 6:
        return None
    return OrderTransfer.objects.select_related('order__vendor', 'from_partner').filter(
        code=code, status='open', expires_at__gt=now).first()


class TakeOverView(APIView):
    """The rider who takes over."""
    permission_classes = [IsAuthenticated]

    def check(self, request, t):
        dp = partner_of(request.user)
        if not dp:
            return 'Not a delivery partner account', 403
        if dp.status != 'approved':
            from delivery_partner.views import not_approved_text
            return not_approved_text(dp), 403
        if t is None:
            return 'This code is wrong or has expired. Ask the other rider to show it again.', 404
        if t.from_partner_id == request.user.pk:
            return 'You cannot take your own order. Give this code to the rider who will take it.', 400
        from deposits.rules import BLOCKED, can_take_orders
        if not can_take_orders(request.user):
            return BLOCKED, 403
        current = batching.active_orders(request.user)
        if current and not (batching.enabled(request.user) and len(current) < batching.max_orders()):
            return 'Finish your own delivery first, then you can take this order.', 409
        return None

    def get(self, request):
        if too_many_tries(request.user):
            return Response({'error': 'Too many tries. Please wait a while.'}, status=429)
        t = find(request.query_params.get('code'), timezone.now())
        if t is None:
            wrong_try(request.user)
        problem = self.check(request, t)
        if problem:
            return Response({'error': problem[0]}, status=problem[1])
        o = t.order
        return Response({'order_id': str(o.pk), 'order': short(o), 'shop': o.vendor.shop_name, 'from': t.from_partner.full_name,
                         'reason': t.get_reason_display(), 'picked_up': o.dp_status in ('picked_up', 'arrived_at_buyer'),
                         'items': o.items.count(), 'payment_mode': o.payment_mode,
                         'collect': str(o.total_amount) if o.payment_mode == 'cod' else None})

    def post(self, request):
        if too_many_tries(request.user):
            return Response({'error': 'Too many tries. Please wait a while.'}, status=429)
        now = timezone.now()
        with transaction.atomic():
            t = find(request.data.get('code'), now)
            if t is None:
                wrong_try(request.user)
            t = t and OrderTransfer.objects.select_for_update().filter(pk=t.pk, status='open').first()
            problem = self.check(request, t)
            if problem:
                return Response({'error': problem[0]}, status=problem[1])
            order = Order.objects.select_for_update().select_related('buyer', 'vendor__user').get(pk=t.order_id)
            if order.delivery_partner_id != t.from_partner_id or order.dp_status not in ACTIVE \
                    or order.status in ('cancelled', 'rejected', 'delivered'):
                t.status = 'cancelled'
                t.save(update_fields=['status'])
                return Response({'error': 'This order can no longer be handed over.'}, status=409)
            order.delivery_partner = request.user
            order.save(update_fields=['delivery_partner', 'updated_at'])
            t.status, t.to_partner, t.done_at = 'done', request.user, now
            t.save(update_fields=['status', 'to_partner', 'done_at'])
            new, old, no = request.user.full_name, t.from_partner.full_name, short(order)
            transaction.on_commit(lambda: (
                tell(order.buyer, order, 'New delivery partner',
                     f'మీ ఆర్డర్ ఇప్పుడు {new} తీసుకొస్తున్నారు. / {new} is now bringing your order #{no}. Your delivery code is the same.'),
                tell(t.from_partner, order, 'Order handed over', f'Order #{no} is now with {new}. You can go online again when you are ready.'),
                order.dp_status in ('accepted', 'arrived_at_shop') and tell(
                    order.vendor.user, order, 'Delivery partner changed', f'Order #{no} will be picked up by {new} instead of {old}.'),
            ))
        return Response({'ok': True, 'order_id': str(order.pk)})
