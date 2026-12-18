"""Help for a delivery partner during a delivery (sir, 18 Dec 2026, point 7).

POST /dp/orders/<id>/problem/  {"kind": ..., "minutes": 5|10|15}
  shop_late           the food needs more time: the customer's time is updated, the shop is asked
  customer_no_answer  at the door: the customer is told to come, a 10 minute wait starts
  breakdown           orders not picked up yet go to other partners; food already on the bike
                      stays with this partner and support is told
  other               support is told
POST /dp/orders/<id>/message/  {"key": ...}   a ready message to the customer, Telugu and English

Support sees open problems on the admin Alerts page. Nothing here cancels an order or
moves money: that stays with support.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from delivery_partner.models import DeliveryPartner
from users.ratelimit import blocked, hit
from .batching import ACTIVE
from .eta import ready_at
from .models import DeliveryOffer, DeliveryProblem, Notification, Order

WAIT_MINUTES = 10       # at the customer's door before calling support
BEFORE_PICKUP = ('accepted', 'arrived_at_shop')
WITH_FOOD = ('picked_up', 'arrived_at_buyer')
MAX_LATE = 3            # times the same order can be reported late
MAX_MESSAGES = 6        # per order in 15 minutes

MESSAGES = {
    'five_min': ('Arriving in 5 minutes', '5 నిమిషాల్లో వస్తున్నాను. / I will be there in 5 minutes.', WITH_FOOD),
    'at_gate': ('Your order is at the door', 'మీ ఇంటి దగ్గర ఉన్నాను, దయచేసి బయటకు రండి. / I am at your place, please come out.', WITH_FOOD),
    'pick_call': ('Please answer the call', 'నేను కాల్ చేస్తున్నాను, దయచేసి ఫోన్ ఎత్తండి. / I am calling you, please answer the phone.', WITH_FOOD),
    'little_late': ('A little late', 'కొంచెం ఆలస్యం అవుతుంది, క్షమించండి. / I will be a little late, sorry.', ACTIVE),
}


def tell(user, order, title, message):
    """A notice that may be sent more than once for an order (create_notification sends each type once)."""
    from .push_service import queue_push_notification
    if user is None:
        return
    n = Notification.objects.create(user=user, type='order_update', title=title, message=message, order=order)
    queue_push_notification(user=user, title=title, message=message, notification=n,
                            payload={'order_id': str(order.pk), 'type': 'order_update'})


def short(order):
    return order.order_number.split('-')[-1]


def waiting_since(order):
    """When the partner said the customer does not answer, for the 10 minute clock in the app."""
    if order.dp_status != 'arrived_at_buyer':
        return None
    p = (DeliveryProblem.objects.filter(order=order, kind='customer_no_answer', partner_id=order.delivery_partner_id)
         .order_by('created_at').first())
    return p and p.created_at


class PartnerOrderView(APIView):
    permission_classes = [IsAuthenticated]

    def own_order(self, request, order_id):
        """Lock and return this partner's active order, or None."""
        if request.user.user_type != 'delivery_partner':
            return None
        return (Order.objects.select_for_update(of=('self',)).select_related('vendor', 'buyer')
                .filter(pk=order_id, delivery_partner=request.user, dp_status__in=ACTIVE)
                .exclude(status__in=('cancelled', 'rejected', 'delivered')).first())


class DPProblemView(PartnerOrderView):
    def post(self, request, order_id):
        kind = request.data.get('kind')
        if kind not in dict(DeliveryProblem.KINDS):
            return Response({'error': 'Please choose the problem.'}, status=400)
        with transaction.atomic():
            # The same lock order as accepting an order: partner first, then the order.
            dp = DeliveryPartner.objects.select_for_update().filter(user_id=request.user.id).first()
            order = self.own_order(request, order_id)
            if dp is None or order is None:
                return Response({'error': 'This order is not active with you.'}, status=404)
            return getattr(self, kind)(request, dp, order)

    def note(self, request, order, kind):
        return DeliveryProblem.objects.create(order=order, partner=request.user, kind=kind, stage=order.dp_status,
                                              note=str(request.data.get('note') or '').strip()[:200])

    def shop_late(self, request, dp, order):
        if order.dp_status not in BEFORE_PICKUP:
            return Response({'error': 'This order is already picked up.'}, status=409)
        if DeliveryProblem.objects.filter(order=order, kind='shop_late').count() >= MAX_LATE:
            return Response({'error': 'You already reported this many times. Please call support.'}, status=409)
        try:
            minutes = int(request.data.get('minutes') or 10)
        except (TypeError, ValueError):
            minutes = 10
        minutes = max(5, min(minutes, 20))
        now = timezone.now()
        order.ready_at = max(now + timedelta(minutes=minutes), ready_at(order))
        order.food_ready_at = None        # the shop said ready, but the food is not there
        order.save(update_fields=['ready_at', 'food_ready_at', 'updated_at'])
        self.note(request, order, 'shop_late')
        tell(order.vendor.user, order, 'Delivery partner is waiting',
             f'డెలివరీ పార్ట్‌నర్ ఆర్డర్ #{short(order)} కోసం ఎదురుచూస్తున్నారు. / The delivery partner is waiting for order #{short(order)}.')
        tell(order.buyer, order, 'Your food needs a little more time',
             f'{order.vendor.shop_name} దగ్గర మీ ఆహారం ఇంకా తయారవుతోంది. / {order.vendor.shop_name} is still preparing your food. The new time is in the app.')
        return Response({'ok': True, 'ready_in_minutes': minutes})

    def customer_no_answer(self, request, dp, order):
        if order.dp_status != 'arrived_at_buyer':
            return Response({'error': 'Use this after you reach the customer.'}, status=409)
        since = waiting_since(order)
        if since is None:
            since = self.note(request, order, 'customer_no_answer').created_at
            tell(order.buyer, order, 'Your order is at the door',
                 'డెలివరీ పార్ట్‌నర్ మీ ఇంటి దగ్గర ఎదురుచూస్తున్నారు. దయచేసి బయటకు రండి లేదా ఫోన్ ఎత్తండి. / '
                 'The delivery partner is waiting outside. Please come out or answer the phone.')
        return Response({'ok': True, 'since': since.isoformat(), 'wait_minutes': WAIT_MINUTES})

    def breakdown(self, request, dp, order):
        """All orders of this partner: the bike cannot carry any of them."""
        from .dispatch_service import create_next_delivery_offer
        orders = list(Order.objects.select_for_update(of=('self',)).select_related('vendor', 'buyer')
                      .filter(delivery_partner=request.user, dp_status__in=ACTIVE)
                      .exclude(status__in=('cancelled', 'rejected', 'delivered')).order_by('pk'))
        moved, kept = [], []
        for o in orders:
            self.note(request, o, 'breakdown')
            if o.dp_status in BEFORE_PICKUP:
                o.delivery_partner, o.dp_status = None, 'unassigned'
                o.save(update_fields=['delivery_partner', 'dp_status', 'updated_at'])
                DeliveryOffer.objects.filter(order=o, delivery_partner=request.user, status='accepted').update(status='cancelled')
                transaction.on_commit(lambda oid=o.pk: create_next_delivery_offer(oid))
                moved.append(short(o))
            else:
                tell(o.buyer, o, 'Your delivery is delayed',
                     'డెలివరీ పార్ట్‌నర్ బండి ఆగిపోయింది. మా సపోర్ట్ సహాయం చేస్తుంది. / '
                     "Your delivery partner's vehicle has broken down. UNIVERIN support is helping.")
                kept.append(short(o))
        # No new offers until the partner goes Online again.
        dp.is_online = False
        dp._offline_reason = 'partner'
        dp.save(update_fields=['is_online', 'updated_at'])
        return Response({'ok': True, 'moved': moved, 'kept': kept})

    def other(self, request, dp, order):
        self.note(request, order, 'other')
        return Response({'ok': True})


class DPMessageView(PartnerOrderView):
    def post(self, request, order_id):
        found = MESSAGES.get(str(request.data.get('key')))
        if not found:
            return Response({'error': 'Unknown message.'}, status=400)
        title, text, stages = found
        with transaction.atomic():
            order = self.own_order(request, order_id)
            if order is None or order.dp_status not in stages:
                return Response({'error': 'This message cannot be sent now.'}, status=409)
            key = f'dpmsg:{order.pk}'
            if blocked(key, MAX_MESSAGES):
                return Response({'error': 'You sent many messages. Please call the customer.'}, status=429)
            hit(key)
            tell(order.buyer, order, f'{title} · #{short(order)}', text)
        return Response({'ok': True})
