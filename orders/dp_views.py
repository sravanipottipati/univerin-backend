from datetime import timedelta
import secrets
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status as http_status
from django.utils import timezone
from django.db import transaction

from . import batching
from .partner_help import waiting_since
from .models import Order, DeliveryOffer
from .receiver_phone import contact_phone
from .views import create_notification
from delivery_partner.models import DeliveryPartner
from django.db.models import Sum


def _is_dp(request):
    return request.user.user_type == 'delivery_partner'


def partner_pay(order):
    """Pay shown to the partner before and during a delivery (saved pay once delivered)."""
    from decimal import Decimal
    from billing.incentives import base_pay, incentives_for
    saved = getattr(order, 'partner_earning', None) if hasattr(order, 'partner_earning') else None
    try:
        if saved is not None:
            return {'pay_base': str(saved.base_pay), 'pay_bonus': str(saved.incentive), 'pay_total': str(saved.total)}
    except Exception:
        pass
    base = Decimal(base_pay(order)).quantize(Decimal('0.01'))
    bonus = sum((Decimal(b['amount']) for b in incentives_for((order.vendor.town or '').strip())), Decimal('0'))
    return {'pay_base': str(base), 'pay_bonus': str(bonus), 'pay_total': str(base + bonus), **pay_parts(order)}


def pay_parts(order):
    """Founder, 1 Jan 2027: the order value without GST and how the rider's pay is made up."""
    from decimal import Decimal
    b = getattr(order, 'pricing_breakdown', None) if hasattr(order, 'pricing_breakdown') else None
    try:
        if b is not None:
            if b.pricing_model == 'A':
                food, share = b.seller_food_value - b.restaurant_discount, b.delivery_allocation
            else:
                food, share = b.food_taxable_value, b.delivery_contribution
            fee = b.customer_delivery_fee
            added = b.partner_compensation - share - fee
            return {'food_value': str(food), 'pay_share': str(share), 'pay_buyer_fee': str(fee),
                    'pay_univerin': str(added), 'pay_tip': '0.00'}
    except Exception:
        pass
    return {'food_value': str(order.subtotal or Decimal('0')), 'pay_share': None, 'pay_buyer_fee': None,
            'pay_univerin': None, 'pay_tip': '0.00'}


class DPAvailableOrdersView(APIView):
    """
    GET /dp/orders/available/
    Show only active delivery offers addressed to the current DP.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_dp(request):
            return Response(
                {'error': 'Not a delivery partner account'},
                status=http_status.HTTP_403_FORBIDDEN
            )

        from orders.models import DeliveryOffer

        dp = DeliveryPartner.objects.filter(
            user_id=request.user.id,
            status='approved',
            is_online=True,
        ).first()

        if dp is None:
            return Response([], status=http_status.HTTP_200_OK)

        offers = (
            DeliveryOffer.objects.filter(
                delivery_partner=request.user,
                status='pending',
                expires_at__gt=timezone.now(),
                order__status__in=['accepted', 'preparing'],
                order__dp_status='offered',
                order__delivery_partner__isnull=True,
            )
            .select_related('order', 'order__vendor', 'order__pricing_breakdown')
            .order_by('offered_at')
        )

        data = [{
            'id': str(offer.order.id),
            'order_number': offer.order.order_number,
            'shop_name': offer.order.vendor.shop_name,
            'shop_address': offer.order.vendor.address,
            'shop_latitude': offer.order.vendor.latitude,
            'shop_longitude': offer.order.vendor.longitude,
            'delivery_address': address_for_rider(offer.order),
            'delivery_latitude': offer.order.delivery_latitude,
            'delivery_longitude': offer.order.delivery_longitude,
            'items': [
                {
                    'product_name': (
                        f"{item.product.name} ({item.variant.name})"
                        if item.variant else item.product.name
                    ),
                    'quantity': item.quantity,
                    'price': str(item.price),
                    'combo': getattr(item.product, 'combo_items', None) or [],
                    'prep_minutes': item.product.prep_minutes,
                }
                for item in offer.order.items.select_related('product', 'variant').all()
            ],
            'total_amount': str(offer.order.total_amount),
            'delivery_fee': str(offer.order.delivery_fee),
            # What the partner earns (fee + 10% share/allocation + bonuses running now), 13 Dec 2026.
            **partner_pay(offer.order),
            **__import__('orders.eta', fromlist=['route_for_partner']).route_for_partner(offer.order, request.user),
            'payment_mode': offer.order.payment_mode,
            'created_at': offer.order.created_at.isoformat(),
            # For a partner already on a delivery: what this order adds.
            'offer_kind': offer.kind,
            'extra_km': offer.extra_km and str(offer.extra_km),
            'extra_minutes': offer.extra_minutes,
            'expires_in': max(0, int((offer.expires_at - timezone.now()).total_seconds())),
        } for offer in offers]

        return Response(data, status=http_status.HTTP_200_OK)


class DPOrderAcceptView(APIView):
    """
    POST /dp/orders/<order_id>/accept/
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        if not _is_dp(request):
            return Response(
                {'error': 'Not a delivery partner account'},
                status=http_status.HTTP_403_FORBIDDEN
            )

        from users.play_review_otp import is_restricted_review_account

        if is_restricted_review_account(request.user.phone_number):
            return Response(
                {'error': 'Review accounts cannot accept real deliveries'},
                status=http_status.HTTP_403_FORBIDDEN,
            )

        with transaction.atomic():
            dp = DeliveryPartner.objects.select_for_update().filter(
                user_id=request.user.id
            ).first()

            if dp is None:
                return Response(
                    {'error': 'Complete onboarding first'},
                    status=http_status.HTTP_400_BAD_REQUEST
                )

            if dp.status != 'approved':
                from delivery_partner.views import not_approved_text
                return Response(
                    {'error': not_approved_text(dp)},
                    status=http_status.HTTP_403_FORBIDDEN
                )

            if not dp.is_online:
                return Response(
                    {'error': 'Go online before accepting orders'},
                    status=http_status.HTTP_403_FORBIDDEN
                )

            try:
                order = Order.objects.select_for_update().get(id=order_id)
            except Order.DoesNotExist:
                return Response(
                    {'error': 'Order not found'},
                    status=http_status.HTTP_404_NOT_FOUND
                )

            now = timezone.now()

            # Require an active, unexpired offer addressed to this DP.
            offer = (
                DeliveryOffer.objects.select_for_update()
                .filter(
                    order=order,
                    delivery_partner=request.user,
                    status='pending',
                )
                .first()
            )

            if offer is None:
                return Response(
                    {'error': 'No pending offer exists for this order'},
                    status=http_status.HTTP_409_CONFLICT
                )

            if offer.expires_at <= now:
                offer.status = 'expired'
                offer.responded_at = now
                offer.save(update_fields=['status', 'responded_at'])

                if order.delivery_partner_id is None and order.dp_status == 'offered':
                    order.dp_status = 'unassigned'
                    order.save(update_fields=['dp_status', 'updated_at'])

                from orders.dispatch_service import create_next_delivery_offer

                transaction.on_commit(
                    lambda order_id=order.id: create_next_delivery_offer(order_id)
                )

                return Response(
                    {'error': 'This delivery offer has expired'},
                    status=http_status.HTTP_409_CONFLICT
                )

            if (
                order.delivery_partner_id is not None
                or order.dp_status != 'offered'
                or order.status not in ['accepted', 'preparing']
            ):
                return Response(
                    {'error': 'This order is no longer available for acceptance'},
                    status=http_status.HTTP_409_CONFLICT
                )

            # Security deposit (founder's document v2.0): new orders only with a paid deposit.
            from deposits.rules import BLOCKED, can_take_orders
            if not can_take_orders(request.user):
                return Response({'error': BLOCKED, 'deposit_required': True}, status=http_status.HTTP_403_FORBIDDEN)

            # One order at a time, unless this one may be added (orders/batching.py).
            current = batching.active_orders(request.user)
            if current:
                refused = batching.may_accept(dp, current, order, offer)
                if refused:
                    return Response({'error': refused}, status=http_status.HTTP_409_CONFLICT)

            order.delivery_partner = request.user
            order.dp_status = 'accepted'
            order.save(update_fields=[
                'delivery_partner',
                'dp_status',
                'updated_at'
            ])

            offer.status = 'accepted'
            offer.responded_at = timezone.now()
            offer.save(update_fields=['status', 'responded_at'])

        return Response(
            {'message': 'Order accepted', 'order_id': str(order.id)},
            status=http_status.HTTP_200_OK
        )


class DPOrderRejectView(APIView):
    """
    POST /dp/orders/<order_id>/reject/
    Reject the current partner's pending offer and dispatch to the next
    eligible partner.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        from django.conf import settings as conf
        if not getattr(conf, 'DP_OFFER_REJECT_ENABLED', False):
            # Founder, 24 Dec 2026: riders do not decline; the offer passes to the next rider by itself.
            return Response({'error': 'Orders cannot be declined. If you cannot take it, leave it: it goes to the next rider by itself.'},
                            status=http_status.HTTP_409_CONFLICT)
        if not _is_dp(request):
            return Response(
                {"error": "Not a delivery partner account"},
                status=http_status.HTTP_403_FORBIDDEN,
            )

        from orders.models import DeliveryOffer
        from orders.dispatch_service import create_next_delivery_offer

        with transaction.atomic():
            try:
                order = Order.objects.select_for_update().get(pk=order_id)
            except Order.DoesNotExist:
                return Response(
                    {"error": "Order not found"},
                    status=http_status.HTTP_404_NOT_FOUND,
                )

            try:
                offer = DeliveryOffer.objects.select_for_update().get(
                    order=order,
                    delivery_partner=request.user,
                    status="pending",
                )
            except DeliveryOffer.DoesNotExist:
                return Response(
                    {"error": "No pending offer found for this order"},
                    status=http_status.HTTP_409_CONFLICT,
                )

            now = timezone.now()

            if offer.expires_at <= now:
                if (
                    order.delivery_partner_id is not None
                    or order.status not in ["accepted", "preparing"]
                    or order.dp_status != "offered"
                ):
                    return Response(
                        {"error": "This order is no longer available for dispatch"},
                        status=http_status.HTTP_409_CONFLICT,
                    )

                offer.status = "expired"
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])

                if order.delivery_partner_id is None and order.dp_status == "offered":
                    order.dp_status = "unassigned"
                    order.save(update_fields=["dp_status", "updated_at"])

                expired = True
            else:
                if order.delivery_partner_id is not None:
                    return Response(
                        {"error": "This order has already been assigned"},
                        status=http_status.HTTP_409_CONFLICT,
                    )

                if order.status not in ["accepted", "preparing"] or order.dp_status != "offered":
                    return Response(
                        {"error": "This order is no longer available for dispatch"},
                        status=http_status.HTTP_409_CONFLICT,
                    )

                offer.status = "rejected"
                offer.responded_at = now
                offer.save(update_fields=["status", "responded_at"])

                order.dp_status = "unassigned"
                order.save(update_fields=["dp_status", "updated_at"])
                expired = False

        # Dispatch after the current offer has been finalized.
        create_next_delivery_offer(order.id)

        if expired:
            return Response(
                {"error": "Offer expired; the next eligible partner will be considered"},
                status=http_status.HTTP_409_CONFLICT,
            )

        return Response(
            {"message": "Offer rejected; the next eligible partner will be considered"},
            status=http_status.HTTP_200_OK,
        )


class DPOrderStatusUpdateView(APIView):
    """
    POST /dp/orders/<order_id>/status/
    body: { "dp_status": "arrived_at_shop" }  (or picked_up, arrived_at_buyer)
    Generates a delivery OTP automatically when moving to picked_up.
    """
    permission_classes = [IsAuthenticated]

    VALID_TRANSITIONS = {
        'accepted':         'arrived_at_shop',
        'arrived_at_shop':  'picked_up',
        'picked_up':        'arrived_at_buyer',
    }

    def post(self, request, order_id):
        if not _is_dp(request):
            return Response({'error': 'Not a delivery partner account'}, status=http_status.HTTP_403_FORBIDDEN)

        new_status = request.data.get('dp_status')

        with transaction.atomic():
            try:
                order = Order.objects.select_for_update().get(
                    id=order_id,
                    delivery_partner=request.user,
                )
            except Order.DoesNotExist:
                return Response(
                    {'error': 'Order not found or not assigned to you'},
                    status=http_status.HTTP_404_NOT_FOUND,
                )

            expected_next = self.VALID_TRANSITIONS.get(order.dp_status)

            if new_status != expected_next:
                return Response(
                    {'error': f'Invalid status transition from {order.dp_status} to {new_status}'},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )

            if new_status == 'picked_up':
                from django.conf import settings as conf_settings
                from .pickup import PickupError, check
                needed = order.vendor.pickup_code_required or getattr(conf_settings, 'PICKUP_CODE_REQUIRED', False)
                if 'pickup_code' in request.data:
                    try:
                        order.pickup_check = check(order, request.data.get('pickup_code'))
                    except PickupError as exc:
                        # The shop needs no code (31 Dec 2026): anything typed is fine, but another order's packet is not.
                        if needed or exc.body.get('pickup_error') == 'wrong_order':
                            return Response(exc.body, status=http_status.HTTP_400_BAD_REQUEST)
                        order.pickup_check = 'none'
                elif needed:
                    return Response({'error': "Ask the restaurant for this order's 4-digit pickup code. It is on the receipt "
                                              "and on the order in the restaurant's app.", 'pickup_error': 'code_needed'},
                                    status=http_status.HTTP_400_BAD_REQUEST)
                elif request.data.get('no_pickup_code') is True:
                    order.pickup_check = 'none'   # shown to admins on the order

            order.dp_status = new_status

            # Generate delivery OTP when the order is picked up.
            if new_status == 'picked_up':
                order.delivery_otp = str(secrets.randbelow(900000) + 100000)
                order.delivery_otp_attempts = 0
                order.status = 'dispatched'

            order.save()

            if new_status == 'picked_up':
                transaction.on_commit(
                    lambda: create_notification(
                        user=order.buyer,
                        notif_type='order_dispatched',
                        title='Out for Delivery 🛵',
                        message='Your order has been picked up! Your delivery OTP is available in the app.',
                        order=order,
                    )
                )

        return Response({
            'message': 'Status updated',
            'dp_status': order.dp_status,
        }, status=http_status.HTTP_200_OK)


class DPVerifyDeliveryOTPView(APIView):
    """
    POST /dp/orders/<order_id>/verify-delivery-otp/
    body: { "otp": "123456" }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        if not _is_dp(request):
            return Response(
                {'error': 'Not a delivery partner account'},
                status=http_status.HTTP_403_FORBIDDEN,
            )

        raw_otp = request.data.get('otp')
        entered_otp = str(raw_otp).strip() if raw_otp is not None else ''

        with transaction.atomic():
            try:
                order = Order.objects.select_for_update().get(
                    id=order_id,
                    delivery_partner=request.user,
                )
            except Order.DoesNotExist:
                return Response(
                    {'error': 'Order not found or not assigned to you'},
                    status=http_status.HTTP_404_NOT_FOUND,
                )

            if order.dp_status != 'arrived_at_buyer':
                return Response(
                    {'error': 'Order is not ready for delivery confirmation'},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )

            if order.delivery_otp_attempts >= 5:
                return Response(
                    {'error': 'Too many incorrect OTP attempts. Contact support.'},
                    status=http_status.HTTP_429_TOO_MANY_REQUESTS,
                )

            if not order.delivery_otp or not (
                len(order.delivery_otp) == 6 and order.delivery_otp.isdigit()
            ):
                return Response(
                    {'error': 'Delivery OTP is unavailable. Contact support.'},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )

            if entered_otp != order.delivery_otp:
                order.delivery_otp_attempts += 1
                order.save(update_fields=['delivery_otp_attempts'])
                return Response(
                    {'error': 'Incorrect OTP. Please check with the customer.'},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )

            order.dp_status = 'delivered'
            order.status = 'delivered'
            order.delivery_otp = None
            order.delivery_otp_attempts = 0
            order.save(update_fields=[
                'dp_status', 'status', 'delivery_otp',
                'delivery_otp_attempts',
            ])

            # Partner pay with peak / rain incentives (Phase 6, founder 11 Dec 2026).
            transaction.on_commit(lambda oid=order.id: _record_earning(oid))
            # Rider referral (28 Dec 2026): the rider who brought this partner may now earn their reward.
            transaction.on_commit(lambda u=request.user: _referral_check(u))
            transaction.on_commit(
                lambda: create_notification(
                    user=order.buyer,
                    notif_type='order_delivered',
                    title='Order Delivered 🎉',
                    message='Your order has been delivered successfully. Enjoy!',
                    order=order,
                )
            )

        return Response(
            {'message': 'Delivery confirmed successfully'},
            status=http_status.HTTP_200_OK,
        )


class DPMyActiveOrderView(APIView):
    """
    GET /dp/orders/active/
    Returns the DP's current in-progress order, if any — used so the app can
    resume the active-order screen if reopened mid-delivery.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_dp(request):
            return Response({'error': 'Not a delivery partner account'}, status=http_status.HTTP_403_FORBIDDEN)

        orders, plan = batching.plan_for(request.user)
        if not orders:
            return Response(None, status=http_status.HTTP_200_OK)

        # ?all=1: every order this partner carries, and the stops in the best order.
        if request.query_params.get('all'):
            stops = batching.stops_json(plan)
            return Response({
                'orders': [active_order_json(o, request.user) for o in orders],
                'stops': stops,
                'total_km': round(plan.km, 1),
                'total_minutes': int(round(plan.minutes)),
            }, status=http_status.HTTP_200_OK)

        # Apps that show one order get the one with the next stop.
        return Response(active_order_json(plan.stops[0]['job'].order, request.user), status=http_status.HTTP_200_OK)


from .rough_location import address_for_rider, is_rough   # founder, 31 Dec 2026


def active_order_json(order, user):
    return {
        'id': str(order.id),
        'order_number': order.order_number,
        'shop_name': order.vendor.shop_name,
        'shop_address': order.vendor.address,
        'shop_latitude': order.vendor.latitude,
        'shop_longitude': order.vendor.longitude,
        'delivery_address': address_for_rider(order),
        'location_rough': is_rough(order),
        'pickup_code_required': bool(order.vendor.pickup_code_required),
        'delivery_latitude': order.delivery_latitude,
        'delivery_longitude': order.delivery_longitude,
        'customer_name': order.buyer.full_name if order.buyer_id else '',
        'contact_phone': contact_phone(order),
        'is_receiver_phone': bool(order.receiver_phone),
        'items': [
            {
                'product_name': (
                    f"{item.product.name} ({item.variant.name})"
                    if item.variant else item.product.name
                ),
                'quantity': item.quantity,
                'price': str(item.price),
                'combo': getattr(item.product, 'combo_items', None) or [],
                'prep_minutes': item.product.prep_minutes,
            }
            for item in order.items.select_related('product', 'variant').all()
        ],
        'dp_status': order.dp_status,
        'total_amount': str(order.total_amount),
        'delivery_fee': str(order.delivery_fee),
        **partner_pay(order),
        **__import__('orders.eta', fromlist=['route_for_partner']).route_for_partner(order, user),
        'payment_mode': order.payment_mode,
        'customer_waiting_since': (lambda at: at and at.isoformat())(waiting_since(order)),
    }


class DPEarningsView(APIView):
    """
    GET /dp/earnings/
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=http_status.HTTP_403_FORBIDDEN)

        from django.db.models.functions import Coalesce
        from billing.earnings import partner_balance
        from billing.models import PartnerEarning

        delivered_orders = Order.objects.filter(
            delivery_partner=request.user,
            dp_status='delivered',
        ).annotate(done_at=Coalesce('delivered_at', 'updated_at'))
        today = timezone.localdate()

        def totals(orders, earnings):
            # Saved pay (base + incentives) where recorded; older deliveries at their delivery fee.
            saved = earnings.aggregate(total=Sum('total'), incentive=Sum('incentive'))
            older = orders.filter(partner_earning__isnull=True).aggregate(total=Sum('delivery_fee'))['total'] or 0
            return (saved['total'] or 0) + older, saved['incentive'] or 0

        mine = PartnerEarning.objects.filter(partner=request.user)
        today_total, today_incentive = totals(
            delivered_orders.filter(done_at__date=today), mine.filter(delivered_at__date=today))
        all_time_total, all_time_incentive = totals(delivered_orders, mine)
        week_start = today - timedelta(days=6)
        week_total, week_incentive = totals(
            delivered_orders.filter(done_at__date__gte=week_start), mine.filter(delivered_at__date__gte=week_start))
        recent = [{'order_number': e.order.order_number, 'shop': e.order.vendor.shop_name,
                   'at': e.delivered_at.isoformat(), 'pay': str(e.base_pay), 'bonus': str(e.incentive), 'total': str(e.total)}
                  for e in mine.select_related('order__vendor').order_by('-delivered_at')[:15]]

        # Founder, 1 Jan 2027: totals for longer periods and the last 10 days order by order.
        def first_of(d, back=0):
            y, m = d.year, d.month - back
            while m <= 0:
                m, y = m + 12, y - 1
            return d.replace(year=y, month=m, day=1)
        this_month = first_of(today)
        ranges = {
            'this_week': (today - timedelta(days=today.weekday()), today),
            'this_month': (this_month, today),
            'last_month': (first_of(today, 1), this_month - timedelta(days=1)),
            'six_months': (first_of(today, 5), today),
            'one_year': (first_of(today, 11), today),
            'last_year': (today.replace(year=today.year - 1, month=1, day=1), today.replace(year=today.year - 1, month=12, day=31)),
        }
        periods = {}
        for key, (a, b) in ranges.items():
            o = delivered_orders.filter(done_at__date__gte=a, done_at__date__lte=b)
            total, incentive = totals(o, mine.filter(delivered_at__date__gte=a, delivered_at__date__lte=b))
            periods[key] = {'from': a.isoformat(), 'to': b.isoformat(), 'earnings': str(total),
                            'deliveries': o.count(), 'incentives': str(incentive)}
        details = []
        for o in (delivered_orders.filter(done_at__date__gte=today - timedelta(days=9))
                  .select_related('vendor', 'pricing_breakdown', 'partner_earning').order_by('-done_at')[:200]):
            saved = getattr(o, 'partner_earning', None) if hasattr(o, 'partner_earning') else None
            parts = pay_parts(o)
            details.append({'order_number': o.order_number, 'shop': o.vendor.shop_name, 'at': o.done_at.isoformat(),
                            **parts, 'pay_bonus': str(saved.incentive) if saved else '0.00',
                            'pay_total': str(saved.total) if saved else str(o.delivery_fee or 0)})

        return Response({
            'periods': periods,
            'details': details,
            'today_earnings': str(today_total),
            'today_deliveries': delivered_orders.filter(done_at__date=today).count(),
            'today_incentives': str(today_incentive),
            'all_time_earnings': str(all_time_total),
            'all_time_deliveries': delivered_orders.count(),
            'all_time_incentives': str(all_time_incentive),
            'week_earnings': str(week_total),
            'week_deliveries': delivered_orders.filter(done_at__date__gte=week_start).count(),
            'week_incentives': str(week_incentive),
            'recent': recent,
            **partner_balance(request.user),
            'payouts': __import__('billing.earnings', fromlist=['partner_payouts']).partner_payouts(request.user),
            'rating': {k: v for k, v in __import__('delivery_partner.ratings', fromlist=['summary']).summary(request.user.id).items()
                       if k in ('average', 'count', 'top_tags')},
        }, status=http_status.HTTP_200_OK)

def _record_earning(order_id):
    try:
        from billing.incentives import record_delivery_earning
        record_delivery_earning(order_id)
        # Phase 1 Part B (1 Jan 2027): the ledger entry, behind LEDGER_ENABLED.
        from ledger.engine import post_order, safe
        from orders.models import Order as _O
        o = _O.objects.select_related('vendor', 'buyer', 'pricing_breakdown', 'partner_earning').filter(pk=order_id).first()
        if o is not None:
            safe(post_order, o)
    except Exception:  # never block the delivery confirmation
        import logging
        logging.getLogger(__name__).exception('Could not record partner earning for %s', order_id)


def _referral_check(user):
    try:
        from delivery_partner.referral import check_reward
        check_reward(user)
    except Exception:
        pass       # a referral problem must never stop a delivery
