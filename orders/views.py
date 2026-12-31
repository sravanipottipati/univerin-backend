import copy
from decimal import Decimal
from orders.commission import PLATFORM_COMMISSION_RATE
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.decorators import api_view, permission_classes
from .models import Order, OrderItem, Notification, Cart
from .serializers import PlaceOrderSerializer, OrderSerializer
from vendors.models import Vendor, Product
from wallet.models import WalletTransaction
from orders.dispatch_service import create_next_delivery_offer, expire_delivery_offer
from orders.refund_service import transition_order_with_refund, RefundError
from django.utils import timezone


def send_push_notification(push_token, title, message, data=None):
    """Send a push notification via Expo's push API"""
    if not push_token:
        return
    try:
        import requests as req
        payload = {
            'to': push_token,
            'title': title,
            'body': message,
            'sound': 'default',
            'data': data or {},
        }
        resp = req.post(
            'https://exp.host/--/api/v2/push/send',
            json=payload,
            headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
            timeout=10,
        )
        print(f"[Push] Sent to {push_token[:20]}... | Response: {resp.json()}")
    except Exception as e:
        print(f"[Push] Error sending push notification: {e}")


def create_notification(user, notif_type, title, message, order=None):
    """Create an in-app notification and queue its push notification."""
    from django.db import transaction
    from orders.push_service import queue_push_notification

    try:
        with transaction.atomic():
            # Preserve existing deduplication for order notifications.
            if order and Notification.objects.filter(
                user=user,
                type=notif_type,
                order=order,
            ).exists():
                return

            notification = Notification.objects.create(
                user=user,
                type=notif_type,
                title=title,
                message=message,
                order=order,
            )

            # Queue only; never make an Expo HTTP request here.
            # Offer messages reach the phone only if the buyer said yes; they always stay in the app's list.
            from users.offer_messages import may_push
            if notif_type != "delivery_offer" and may_push(user, notif_type):
                queue_push_notification(
                    user=user,
                    title=title,
                    message=message,
                    notification=notification,
                    payload={
                        "order_id": str(order.id) if order else None,
                        "type": notif_type,
                    },
                )

            return notification

    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Failed to create notification for user %s",
            user.pk,
        )
        return None



def with_order_details(qs):
    """Load what OrderSerializer reads in a few queries, not several per order."""
    return (qs.select_related('vendor', 'buyer', 'review', 'return_request', 'refund__admin_decision')
              .prefetch_related('items__product', 'items__variant'))

class CodCheckoutStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from uuid import UUID

        if request.user.user_type != 'buyer':
            return Response(
                {'error': 'Only buyers can check COD checkout status.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        raw_id = request.query_params.get('client_request_id')

        try:
            request_id = UUID(raw_id) if raw_id else None
        except (ValueError, TypeError, AttributeError):
            request_id = None

        if request_id is None:
            return Response(
                {'error': 'A valid client_request_id is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        order = Order.objects.filter(
            buyer=request.user,
            payment_mode='cod',
            client_request_id=request_id,
        ).first()

        if order is None:
            return Response(
                {'found': False},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {'found': True, 'order': OrderSerializer(order).data},
            status=status.HTTP_200_OK,
        )


class PlaceOrderView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.user_type != 'buyer':
            return Response(
                {'error': 'Only buyers can place orders'},
                status=status.HTTP_403_FORBIDDEN
            )
        from adminpanel.models import BuyerHold
        if BuyerHold.objects.filter(user_id=request.user.id).exists():
            return Response(
                {'error': 'Your account is on hold. Please contact UNIVERIN support from Help.'},
                status=status.HTTP_403_FORBIDDEN
            )
        from users.play_review_otp import is_restricted_review_account

        if is_restricted_review_account(request.user.phone_number):
            return Response(
                {'error': 'Review accounts cannot place real orders'},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = PlaceOrderSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        data = serializer.validated_data

        if data.get('payment_mode', 'cod') != 'cod':
            return Response(
                {'error': 'Online payments must use verified Razorpay checkout.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        # Online payment only (founder, 17 Dec 2026). Old app versions still show the choice.
        # A repeated request for an order already placed still gets its answer below.
        from django.conf import settings
        if not settings.COD_ENABLED and not Order.objects.filter(
                buyer=request.user, payment_mode='cod', client_request_id=data['client_request_id']).exists():
            return Response(
                {'error': 'Cash on Delivery is not available. Please choose online payment.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        from orders.cod_idempotency import cod_request_fingerprint

        try:
            request_hash = cod_request_fingerprint(data)
        except (ValueError, TypeError, KeyError) as exc:
            return Response(
                {'error': str(exc)},
                status=status.HTTP_400_BAD_REQUEST
            )

        request_id = data['client_request_id']

        from django.db import transaction

        with transaction.atomic():
            # Serialize COD checkouts for the same buyer.
            from django.contrib.auth import get_user_model
            buyer_model = get_user_model()
            buyer_model.objects.select_for_update().get(pk=request.user.pk)

            existing = Order.objects.filter(
                buyer=request.user,
                payment_mode='cod',
                client_request_id=request_id,
            ).first()

            if existing is not None:
                if existing.client_request_hash != request_hash:
                    return Response(
                        {'error': 'This checkout request ID was already used for different order details.'},
                        status=status.HTTP_409_CONFLICT
                    )

                return Response(
                    {
                        'message': 'Order already placed successfully!',
                        'order': OrderSerializer(existing).data,
                    },
                    status=status.HTTP_200_OK
                )

            try:
                vendor = Vendor.objects.get(id=data['vendor_id'], status='approved', is_visible=True)
            except Vendor.DoesNotExist:
                return Response(
                    {'error': 'Shop not found or not approved'},
                    status=status.HTTP_404_NOT_FOUND
                )
            # Block order if vendor has no bank details
            if not vendor.bank_account_number or not vendor.bank_ifsc_code:
                return Response(
                    {'error': 'This shop is currently not accepting orders. Please try another shop.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            # Shop timings and breaks (12 Dec 2026): no orders while it is closed.
            from vendors.hours import closed_message, status as shop_status
            shop_now = shop_status(vendor)
            if not shop_now['open']:
                return Response({'error': closed_message(shop_now), 'shop_closed': True, 'opens_at': shop_now['opens_at']},
                                status=status.HTTP_400_BAD_REQUEST)
            from decimal import Decimal
            from orders.checkout_pricing import calculate_checkout_total
            from orders.rough_location import refuse
            problem = refuse(data.get('delivery_latitude'), data.get('delivery_longitude'), data.get('location_confirmed'))
            if problem:
                return Response(problem, status=status.HTTP_400_BAD_REQUEST)

            try:
                pricing = calculate_checkout_total(
                    vendor,
                    data['items'],
                    data.get('delivery_latitude'),
                    data.get('delivery_longitude'),
                    user=request.user,
                    coupon_code=request.data.get('coupon_code') or None,
                )
            except (ValueError, TypeError, ArithmeticError) as exc:
                return Response(
                    {'error': str(exc)},
                    status=status.HTTP_400_BAD_REQUEST
                )

            order_items = pricing['items']
            subtotal = pricing['subtotal']
            platform_fee = pricing['platform_fee']
            delivery_fee_incl_gst = pricing['delivery_fee_incl_gst']

            # Preserve the existing Order financial field structure.
            delivery_fee = (
                delivery_fee_incl_gst / Decimal('1.18')
            ).quantize(Decimal('0.01'))
            gst_on_delivery = delivery_fee_incl_gst - delivery_fee

            # Platform commission: 20% for every seller category
            # (founder decision, 7 Dec 2026).
            commission_rate = PLATFORM_COMMISSION_RATE

            commission_amount = (
                subtotal * commission_rate / Decimal('100')
            ).quantize(Decimal('0.01'))
            gst_on_platform = (
                (platform_fee + delivery_fee) * Decimal('0.18')
            ).quantize(Decimal('0.01'))
            tcs_amount = (
                subtotal * Decimal('0.01')
            ).quantize(Decimal('0.01'))

            grand_total = pricing['total']

            billing = pricing.get('billing')
            if billing:
                # Billing phase 1: money columns come from the saved breakdown.
                from billing.checkout import order_fields, commission_rate as v2_rate
                _v2 = order_fields(billing)
                delivery_fee = _v2['delivery_fee']
                gst_on_delivery = _v2['gst_on_delivery']
                commission_amount = _v2['commission_amount']
                gst_on_platform = _v2['gst_on_platform']
                commission_rate = v2_rate(pricing.get('billing_config_id'), pricing.get('billing'))

            # Generate order number with shop initials
            from .models import generate_order_number
            order_num = generate_order_number(vendor=vendor)

            order = Order.objects.create(
                order_number=order_num,
                buyer=request.user,
                client_request_id=request_id,
                client_request_hash=request_hash,
                vendor=vendor,
                subtotal=subtotal,
                platform_fee=platform_fee,
                delivery_fee=delivery_fee,
                gst_on_delivery=gst_on_delivery,
                commission_rate=commission_rate,
                commission_amount=commission_amount,
                gst_on_platform=gst_on_platform,
                tcs_amount=tcs_amount,
                total_amount=grand_total,
                delivery_address=data['delivery_address'],
                delivery_latitude=data.get('delivery_latitude'),
                delivery_longitude=data.get('delivery_longitude'),
                instructions=data.get('instructions', ''),
                receiver_phone=data.get('receiver_phone') or '',
                payment_mode=data.get('payment_mode', 'cod'),
                status='placed'
            )
            for item in order_items:
                OrderItem.objects.create(
                    order=order,
                    product=item['product'],
                    variant=item.get('variant'),
                    quantity=item['quantity'],
                    price=item['price'],
                    gst_rate_at_purchase=item['gst_rate'],
                    gst_pricing_mode_at_purchase=item.get('pricing_mode') or getattr(
                        item['product'], 'gst_pricing_mode', 'exclusive'
                    ),
                    customisation=item.get('customisation') or [],
                )
            if billing:
                from billing.checkout import save_for_order
                save_for_order(order, billing, pricing.get('billing_config_id'))
            # Notify vendor about new order
            create_notification(
                user=vendor.user,
                notif_type='new_order',
                title='New Order Received',
                message=f'Order #{order.order_number.split("-")[-1]} received for ₹{order.subtotal}',
                order=order,
            )
            # Notify buyer order placed
            create_notification(
                user=request.user,
                notif_type='order_placed',
                title='Order Placed Successfully',
                message=f'Your order from {vendor.shop_name} has been placed!',
                order=order,
            )
            # ── Clear cart after successful order ──────────────────
            Cart.objects.filter(buyer=request.user, vendor=vendor).delete()

            return Response({
                'message': 'Order placed successfully!',
                'order': OrderSerializer(order).data
            }, status=status.HTTP_201_CREATED)


class BuyerOrdersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        orders     = list(with_order_details(Order.objects.filter(buyer=request.user)).order_by('-created_at'))
        rows = OrderSerializer(orders, many=True).data
        for row, order in zip(rows, orders):
            row['multi_checkout'] = order.multi_checkout_id      # only the buyer sees this link
        return Response({'count': len(orders), 'orders': rows})


class VendorOrdersView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            vendor = request.user.vendor
        except Exception:
            return Response({'error': 'You do not have a shop'}, status=400)
        from billing.earnings import seller_earning_json, with_money
        orders = list(with_money(with_order_details(Order.objects.filter(vendor=vendor)))
                      .select_related('delivery_partner').order_by('-created_at'))
        rows = OrderSerializer(orders, many=True).data
        from .pickup import pickup_json
        for row, order in zip(rows, orders):
            row.update(pickup_json(order))
            # Who is coming, and their number, only while the order is running.
            partner = order.delivery_partner if order.status in ('accepted', 'preparing', 'dispatched') else None
            row['partner_name'] = partner.full_name if partner else None
            row['partner_phone'] = partner.phone_number if partner else None
            row['earning'] = seller_earning_json(order)
            row['restaurant_settlement'] = row['earning']['you_get']   # name used by app 1.0.3
            row['delivered_at'] = order.done_at.isoformat() if order.status == 'delivered' else None
        return Response({'count': len(orders), 'orders': rows})



class VendorRequestDeliveryView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        if request.user.user_type != "vendor":
            return Response({"error": "Seller access required"}, status=403)

        try:
            vendor = request.user.vendor
        except Exception:
            return Response({"error": "Seller shop not found"}, status=403)

        try:
            order = Order.objects.get(id=order_id, vendor=vendor)
        except Order.DoesNotExist:
            return Response({"error": "Order not found"}, status=404)

        if order.status not in ["accepted", "preparing"]:
            return Response(
                {"error": "Order must be accepted or preparing"},
                status=400,
            )

        if order.delivery_partner_id is not None:
            return Response(
                {"error": "Delivery Partner already assigned"},
                status=400,
            )

        if order.dp_status not in ["unassigned", "offered"]:
            return Response(
                {"error": "Order is not eligible for dispatch"},
                status=400,
            )

        from .models import DeliveryOffer

        expired_offer_ids = list(
            DeliveryOffer.objects.filter(
                order=order,
                status="pending",
                expires_at__lte=timezone.now(),
            ).values_list("id", flat=True)
        )

        for offer_id in expired_offer_ids:
            expire_delivery_offer(offer_id)

        order.refresh_from_db()

        if DeliveryOffer.objects.filter(order=order, status="pending").exists():
            return Response(
                {"message": "A delivery offer is already pending"},
                status=200,
            )

        try:
            offer = create_next_delivery_offer(order.id)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "Seller dispatch request failed for order %s", order.id
            )
            return Response(
                {"error": "Unable to request delivery right now"},
                status=500,
            )

        if offer is None:
            return Response(
                {"message": "No eligible Delivery Partners nearby. Please retry shortly."},
                status=200,
            )

        return Response(
            {"message": "Delivery offer sent successfully", "offer_id": str(offer.id)},
            status=200,
        )

class UpdateOrderStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        try:
            order = Order.objects.get(id=order_id)
        except Order.DoesNotExist:
            return Response({'error': 'Order not found'}, status=404)
        new_status = request.data.get('status')
        user       = request.user
        # Vendor actions
        if user.user_type == 'vendor':
            try:
                vendor = user.vendor
            except Exception:
                return Response({'error': 'Not a vendor'}, status=400)
            if order.vendor != vendor:
                return Response({'error': 'This is not your order'}, status=403)
            allowed = ['accepted', 'rejected', 'preparing']
            if new_status not in allowed:
                return Response({'error': f'Invalid status. Choose from: {allowed}'}, status=400)
            if new_status == 'rejected':
                try:
                    order = transition_order_with_refund(
                        order.id, target_status='rejected'
                    )
                except RefundError as exc:
                    return Response({'error': str(exc)}, status=409)
            elif new_status == 'accepted' and order.status != 'placed':
                return Response(
                    {'error': 'Only placed orders can be accepted'},
                    status=409,
                )
            elif new_status == 'preparing' and order.status != 'accepted':
                return Response(
                    {'error': 'Only accepted orders can be prepared'},
                    status=409,
                )

            # Record platform fee when accepted
            if new_status == 'accepted' and order.status == 'placed':
                WalletTransaction.objects.create(
                    vendor=order.vendor,
                    order=order,
                    amount=order.platform_fee,
                    transaction_type='debit',
                    status='pending',
                    description=f'Platform fee for order {order.id}'
                )
            was_first_acceptance = (
                new_status == 'accepted' and order.status == 'placed'
            )

            if was_first_acceptance:
                # Chosen by the seller on accept; otherwise the slowest item's own time, else 10 min.
                from datetime import timedelta as _td
                from django.utils import timezone as _tz
                try:
                    mins = int(request.data.get('prep_minutes'))
                except (TypeError, ValueError):
                    from .eta import DEFAULT_PREP, suggested_prep
                    mins = suggested_prep(order)
                    mins = DEFAULT_PREP if mins is None else mins
                mins = max(0, min(mins, 120))
                order.prep_minutes = mins
                order.ready_at = _tz.now() + _td(minutes=mins)

            if new_status != 'rejected':
                # Accepting starts the cooking: there is no separate "start preparing" step (founder, 18 Dec 2026).
                order.status = 'preparing' if was_first_acceptance else new_status
                order.save()

            # Start dispatch only on the first Seller acceptance.
            if was_first_acceptance:
                try:
                    create_next_delivery_offer(order.id)
                except Exception:
                    # Preserve the existing Seller response if dispatch
                    # encounters an error. Dispatch retry handling will
                    # be implemented separately.
                    import logging
                    logging.getLogger(__name__).exception(
                        "Failed to initiate DP dispatch for order %s",
                        order.id,
                    )

            # Notify buyer of status change
            STATUS_MESSAGES = {
                'accepted':   ('Order Accepted ✅',   f'{vendor.shop_name} accepted your order and is preparing it.'),
                'rejected':   ('Order Rejected ❌',   f'{vendor.shop_name} rejected your order.'),
                'preparing':  ('Being Prepared 👨‍🍳',  f'{vendor.shop_name} is preparing your order.'),
                'dispatched': ('Out for Delivery 🛵', 'Your order is on the way!'),
                'delivered':  ('Order Delivered 🎉',  'Your order has been delivered. Enjoy!'),
            }
            if new_status in STATUS_MESSAGES:
                title, message = STATUS_MESSAGES[new_status]
                create_notification(
                    user=order.buyer,
                    notif_type=f'order_{new_status}',
                    title=title,
                    message=message,
                    order=order,
                )
            return Response({
                'message': f'Order status updated to {new_status}',
                'order':   OrderSerializer(order).data
            })
        # Buyer cancel
        elif user.user_type == 'buyer':
            if order.buyer != user:
                return Response({'error': 'Not your order'}, status=403)
            if new_status != 'cancelled':
                return Response({'error': 'Buyers can only cancel orders'}, status=400)
            from .buyer_cancel import CancelError, cancel_by_buyer
            try:
                order = cancel_by_buyer(order.id, user, request.data.get('otp'))
            except CancelError as exc:
                return Response({'error': str(exc), **exc.extra}, status=exc.status)
            return Response({'message': 'Order cancelled', 'order': OrderSerializer(order).data})
        return Response({'error': 'Unauthorized'}, status=403)


class OrderDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        try:
            order = Order.objects.get(id=order_id)
        except Order.DoesNotExist:
            return Response({'error': 'Order not found'}, status=404)
        user = request.user
        if order.buyer != user and (
            not hasattr(user, 'vendor') or order.vendor != user.vendor
        ):
            return Response({'error': 'Unauthorized'}, status=403)
        data = OrderSerializer(order).data
        from billing.checkout import customer_bill
        data['bill'] = customer_bill(order)

        if (
            order.buyer_id == user.id
            and order.dp_status in ('picked_up', 'arrived_at_buyer')
            and order.delivery_otp
        ):
            data['delivery_otp'] = order.delivery_otp
        if order.buyer_id == user.id:
            # Paid together with other shops: the app links to the whole payment. Never sent to a shop.
            data['multi_checkout'] = order.multi_checkout_id
            # The website's tracking map (25 Dec 2026): the buyer's own pin and the shop.
            num = lambda v: float(v) if v is not None else None
            data['delivery_point'] = {'lat': num(order.delivery_latitude), 'lng': num(order.delivery_longitude)}
            data['shop_point'] = {'lat': num(order.vendor.latitude), 'lng': num(order.vendor.longitude)}
            # Why is my order late? (25 Dec 2026)
            from .late import delay, enabled_for as delay_on
            data['delay'] = delay(order) if delay_on(user) else None
            from .share import enabled_for as share_on
            data['can_share'] = share_on(user)

        if order.vendor.user_id == user.id:
            from billing.earnings import seller_earning_json, with_money
            from .pickup import pickup_json
            data.update(pickup_json(order))
            data['earning'] = seller_earning_json(with_money(Order.objects.filter(pk=order.pk)).get())

        return Response(data)


# ─── NOTIFICATION VIEWS ───────────────────────────────────────────────────────

class NotificationListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        notifications = Notification.objects.filter(user=request.user)[:50]
        data = [{
            'id':         str(n.id),
            'type':       n.type,
            'title':      n.title,
            'message':    n.message,
            'is_read':    n.is_read,
            'order_id':   str(n.order.id) if n.order else None,
            'created_at': n.created_at.isoformat(),
        } for n in notifications]
        return Response({
            'count':         len(data),
            'unread':        sum(1 for n in data if not n['is_read']),
            'notifications': data,
        })


class MarkNotificationReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, notif_id=None):
        if notif_id:
            Notification.objects.filter(id=notif_id, user=request.user).update(is_read=True)
        else:
            Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        return Response({'message': 'Marked as read'})


class ClearNotificationsView(APIView):
    permission_classes = [IsAuthenticated]
    def delete(self, request):
        Notification.objects.filter(user=request.user).delete()
        return Response({'message': 'Notifications cleared'})

class SubmitReviewView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        try:
            order = Order.objects.get(id=order_id, buyer=request.user)
        except Order.DoesNotExist:
            return Response({'error': 'Order not found'}, status=404)
        if order.status != 'delivered':
            return Response({'error': 'Can only review delivered orders'}, status=400)
        if hasattr(order, 'review'):
            return Response({'error': 'Already reviewed'}, status=400)
        def stars(raw, required):
            if raw in (None, '') and not required:
                return None
            try:
                v = int(raw)
            except (TypeError, ValueError):
                v = 0
            if not 1 <= v <= 5:
                raise ValueError
            return v

        def tag_list(raw):
            if not isinstance(raw, list):
                return []
            return [str(t)[:40] for t in raw if str(t).strip()][:10]

        try:
            rating = stars(request.data.get('rating', 5), True)
            dp_rating = stars(request.data.get('dp_rating'), False)
        except ValueError:
            return Response({'error': 'Ratings must be 1 to 5 stars.'}, status=400)
        if dp_rating is not None and not order.delivery_partner_id:
            return Response({'error': 'No delivery partner on this order.'}, status=400)
        comment = (request.data.get('comment', '') or '')[:2000]
        from .models import Review
        review = Review.objects.create(
            order=order, buyer=request.user,
            vendor=order.vendor, rating=rating, comment=comment,
            tags=tag_list(request.data.get('tags')),
            delivery_partner_id=order.delivery_partner_id if dp_rating is not None else None,
            dp_rating=dp_rating, dp_tags=tag_list(request.data.get('dp_tags')) if dp_rating is not None else [],
        )
        return Response({
            'message': 'Review submitted successfully!',
            'rating':  review.rating,
            'comment': review.comment,
            'dp_rating': review.dp_rating,
        }, status=201)

    def get(self, request, order_id):
        try:
            order = Order.objects.get(id=order_id, buyer=request.user)
            partner = (order.delivery_partner.full_name or '').split(' ')[0] if order.delivery_partner_id else None
            if hasattr(order, 'review'):
                return Response({
                    'has_review': True,
                    'rating':     order.review.rating,
                    'comment':    order.review.comment,
                    'dp_rating':  order.review.dp_rating,
                    'partner_name': partner,
                })
            return Response({'has_review': False, 'partner_name': partner})
        except Order.DoesNotExist:
            return Response({'error': 'Order not found'}, status=404)


from vendors.customisation import CustomisationError, resolve_selection, selection_from_lines

# ─── CART VIEWS ───────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_cart(request):
    cart_items = Cart.objects.filter(
        buyer=request.user,
        vendor__is_visible=True
    ).select_related('product', 'vendor')

    from billing.choice import Pricer
    from billing.commercial import FreeDelivery
    pricer, free = Pricer(request.user), FreeDelivery.of(request)
    data = []
    for item in cart_items:
        data.append({
            'id':            str(item.id),
            'product_id':    str(item.product.id),
            'product_name':  f"{item.product.name} ({item.variant.name})" if item.variant else item.product.name,
            # Saved cart price is what the buyer saw when adding; without one, show today's buyer price.
            'product_price': str(item.price) if item.price else pricer.price(item.vendor, str(item.product.price)),
            'product_mrp':   pricer.price(item.vendor, str(item.variant.mrp)) if item.variant and item.variant.mrp else (pricer.price(item.vendor, str(item.product.mrp)) if item.product.mrp else None),
            'variant_id':    str(item.variant.id) if item.variant else None,
            'base_product_id': str(item.product.id),
            'product_image': str(item.product.image) if item.product.image else '',
            'product_gst':   str(item.product.gst_percentage),
            'product_gst_pricing_mode': item.product.gst_pricing_mode,
            'vendor_id':     str(item.vendor.id),
            'vendor_name':   item.vendor.shop_name,
            # Free-delivery threshold: the same value checkout uses.
            'vendor_mov':    free.above(item.vendor, float(item.vendor.min_order or 0)),
            'vendor_billing': free.cart_rates(item.vendor),      # None while the old billing is used
            'vendor_lat':    item.vendor.latitude,
            'vendor_lng':    item.vendor.longitude,
            'vendor_gstin':  item.vendor.gstin,
            'quantity':      item.quantity,
            'subtotal':      str(item.subtotal),
            'customisation': item.customisation or [],
            'custom_key':    item.custom_key,
            'selection':     selection_from_lines(item.customisation),
        })
    total = sum(float(i['subtotal']) for i in data)
    return Response({
        'items': data,
        'total': round(total, 2),
        'count': len(data),
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_to_cart(request):
    product_id = request.data.get('product_id')
    vendor_id  = request.data.get('vendor_id')
    variant_id = request.data.get('variant_id', None)
    price      = request.data.get('price', None)
    quantity   = int(request.data.get('quantity', 1))

    try:
        product = Product.objects.get(id=product_id, vendor_id=vendor_id, vendor__is_visible=True)
        vendor  = Vendor.objects.get(id=vendor_id, is_visible=True)
    except Product.DoesNotExist:
        return Response({'error': 'Product not found'}, status=404)
    except Vendor.DoesNotExist:
        return Response({'error': 'Vendor not found'}, status=404)

    variant = None
    if variant_id:
        try:
            from vendors.models import ProductVariant
            variant = ProductVariant.objects.get(id=variant_id, product=product)
        except Exception:
            pass

    # Customised items: the server checks the choices and sets the price.
    # With no choices sent, reply with the options so the app can ask.
    from billing.choice import Pricer
    pricer = Pricer(request.user)
    lines, custom_key = [], ''
    if product.customisations and not request.data.get('customisation'):
        return Response({
            'error': 'Please choose your options for this item.',
            'needs_customisation': True,
            # Prices as this buyer sees them (Model A adds the margin).
            'customisations': pricer.product(vendor, {'customisations': copy.deepcopy(product.customisations)})['customisations'],
            'product_name': f"{product.name} ({variant.name})" if variant else product.name,
            'base_price': pricer.price(vendor, str(variant.price if variant else product.price)),
        }, status=400)
    if product.customisations or request.data.get('customisation'):
        try:
            lines, extra, custom_key = resolve_selection(
                product.customisations, request.data.get('customisation'))
        except CustomisationError as exc:
            return Response({'error': str(exc)}, status=400)
        price = Decimal(pricer.price(vendor, str((variant.price if variant else product.price) + extra)))

    cart_item, created = Cart.objects.get_or_create(
        buyer=request.user,
        product=product,
        variant=variant,
        custom_key=custom_key,
        defaults={'vendor': vendor, 'quantity': quantity, 'price': price,
                  'customisation': lines}
    )
    if not created:
        cart_item.quantity += quantity
        if price: cart_item.price = price
        cart_item.save()

    return Response({
        'message':  'Added to cart',
        'quantity': cart_item.quantity,
        'cart_id':  str(cart_item.id),
    })


@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def update_cart_item(request, item_id):
    try:
        item = Cart.objects.get(id=item_id, buyer=request.user)
    except Cart.DoesNotExist:
        return Response({'error': 'Cart item not found'}, status=404)

    quantity = int(request.data.get('quantity', 1))
    if quantity <= 0:
        item.delete()
        return Response({'message': 'Item removed from cart'})

    item.quantity = quantity
    item.save()
    return Response({
        'message':  'Cart updated',
        'quantity': item.quantity,
    })


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def remove_from_cart(request, item_id):
    try:
        item = Cart.objects.get(id=item_id, buyer=request.user)
        item.delete()
        return Response({'message': 'Removed from cart'})
    except Cart.DoesNotExist:
        return Response({'error': 'Cart item not found'}, status=404)


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def clear_cart(request):
    vendor_id = request.data.get('vendor_id') or request.query_params.get('vendor_id')
    if vendor_id:
        deleted_count, _ = Cart.objects.filter(buyer=request.user, vendor_id=vendor_id).delete()
    else:
        deleted_count, _ = Cart.objects.filter(buyer=request.user).delete()
    return Response({
        'message': f'Cart cleared ({deleted_count} items removed)'
    })

# ─── COUPON VIEWS ─────────────────────────────────────────────────────────────
from django.utils.timezone import now as tz_now

class ValidateCouponView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .models import Coupon
        code         = request.data.get('code', '').upper().strip()
        order_amount = float(request.data.get('order_amount', 0))

        if not code:
            return Response({'error': 'Coupon code required'}, status=400)

        try:
            coupon = Coupon.objects.get(
                code=code,
                is_active=True,
                valid_from__lte=tz_now(),
                valid_until__gte=tz_now(),
            )
        except Coupon.DoesNotExist:
            return Response({'error': 'Invalid or expired coupon'}, status=400)

        if coupon.used_count >= coupon.max_uses:
            return Response({'error': 'Coupon usage limit reached'}, status=400)

        if order_amount < float(coupon.min_order):
            return Response({
                'error': f'Minimum order amount is ₹{coupon.min_order}'
            }, status=400)

        if coupon.discount_type == 'percent':
            discount = round(order_amount * float(coupon.discount_value) / 100, 2)
        else:
            discount = float(coupon.discount_value)

        return Response({
            'valid':    True,
            'code':     coupon.code,
            'discount': discount,
            'message':  f'Coupon applied! You save ₹{discount}',
        })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def submit_return(request, order_id):
    try:
        order = Order.objects.get(id=order_id, buyer=request.user)
    except Order.DoesNotExist:
        return Response({'error': 'Order not found'}, status=404)
    if order.status != 'delivered':
        return Response({'error': 'Can only return delivered orders'}, status=400)
    reason  = request.data.get('reason', '')
    comment = request.data.get('comment', '')
    if not reason:
        return Response({'error': 'Please provide a reason'}, status=400)
    if hasattr(order, 'return_request'):
        return Response({'error': 'Return already submitted for this order'}, status=400)
    from .models import ReturnRequest
    ReturnRequest.objects.create(order=order, buyer=request.user, reason=reason, comment=comment)
    Notification.objects.create(
        user=request.user,
        title='Return Request Submitted',
        message=f'Return request for Order #{order.order_number}: {reason}',
        type='order',
    )
    return Response({
        'message': 'Return request submitted successfully. Our team will review your request and provide an update.',
        'order_id': str(order.id),
        'reason': reason,
    })


class RefundRequestView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        """Buyer requests a refund"""
        from .models import Refund
        try:
            order = Order.objects.get(id=order_id, buyer=request.user, status='delivered')
        except Order.DoesNotExist:
            return Response({'error': 'Order not found or not eligible for refund'}, status=404)

        if hasattr(order, 'refund'):
            return Response({'error': 'Refund already requested for this order'}, status=400)

        reason = request.data.get('reason', '').strip()
        if not reason:
            return Response({'error': 'Please provide a reason for refund'}, status=400)

        comment = request.data.get('comment', '').strip()
        photo = request.FILES.get('photo', None)

        refund = Refund.objects.create(
            order=order,
            requested_by=request.user,
            reason=reason,
            comment=comment or None,
            photo=photo or None,
            status='requested'
        )
        return Response({
            'message': 'Refund request submitted successfully',
            'refund_id': str(refund.id),
            'status': refund.status
        }, status=201)

    def get(self, request, order_id):
        """Get refund status for an order"""
        from .models import Refund
        try:
            order = Order.objects.get(id=order_id, buyer=request.user)
            refund = order.refund
            return Response({
                'refund_id': str(refund.id),
                'status': refund.status,
                'reason': refund.reason,
                'admin_note': refund.admin_note,
                'requested_at': refund.requested_at,
            })
        except (Order.DoesNotExist, Refund.DoesNotExist):
            return Response({'error': 'No refund found'}, status=404)


class AdminRefundView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Admin — list all refund requests"""
        from .models import Refund
        if not request.user.is_staff:
            return Response({'error': 'Admin access required'}, status=403)
        refunds = Refund.objects.select_related('order', 'requested_by').order_by('-requested_at')
        data = [{
            'refund_id':    str(r.id),
            'order_number': r.order.order_number,
            'buyer':        r.requested_by.phone_number,
            'reason':       r.reason,
            'status':       r.status,
            'admin_note':   r.admin_note,
            'requested_at': r.requested_at,
            'amount':       float(r.order.total_amount),
        } for r in refunds]
        return Response(data)

    def post(self, request, refund_id):
        """Admin — approve or reject a refund"""
        from .models import Refund
        if not request.user.is_staff:
            return Response({'error': 'Admin access required'}, status=403)
        try:
            refund = Refund.objects.get(id=refund_id)
        except Refund.DoesNotExist:
            return Response({'error': 'Refund not found'}, status=404)

        action     = request.data.get('action')  # 'approve' or 'reject'
        admin_note = request.data.get('admin_note', '')

        if action == 'approve':
            refund.status     = 'approved'
            refund.admin_note = admin_note
            refund.approved_by = request.user
            refund.save()
            # Generate credit notes
            try:
                from invoices.invoice_generator import generate_seller_dashboard_invoice, generate_commission_invoice
                # TODO: generate credit note PDFs
            except Exception as e:
                print(f"Credit note generation error: {e}")
            return Response({'message': 'Refund approved', 'status': 'approved'})

        elif action == 'reject':
            refund.status     = 'rejected'
            refund.admin_note = admin_note
            refund.save()
            return Response({'message': 'Refund rejected', 'status': 'rejected'})

        return Response({'error': 'Invalid action. Use approve or reject'}, status=400)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def cancel_order(request, order_id):
    """Buyer cancels; body {"otp"} only when the restaurant has accepted. Rules: orders/buyer_cancel.py"""
    from .buyer_cancel import CancelError, cancel_by_buyer
    try:
        order = cancel_by_buyer(order_id, request.user, request.data.get('otp'))
    except Order.DoesNotExist:
        return Response({'error': 'Order not found'}, status=404)
    except CancelError as exc:
        return Response({'error': str(exc), **exc.extra}, status=exc.status)
    return Response({'message': 'Order cancelled successfully', 'order': OrderSerializer(order).data})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def cancel_order_otp(request, order_id):
    """Send the OTP that confirms cancelling an accepted order."""
    from .buyer_cancel import CancelError, send_cancel_otp
    try:
        last4 = send_cancel_otp(order_id, request.user)
    except Order.DoesNotExist:
        return Response({'error': 'Order not found'}, status=404)
    except CancelError as exc:
        return Response({'error': str(exc), **exc.extra}, status=exc.status)
    return Response({'message': 'OTP sent', 'phone_last4': last4})


# ─── BUYER LIVE DELIVERY TRACKING ────────────────────────────────────────────
class BuyerDeliveryTrackingView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        from django.utils import timezone
        from datetime import timedelta
        from delivery_partner.models import DeliveryPartner

        try:
            order = Order.objects.get(id=order_id, buyer=request.user)
        except Order.DoesNotExist:
            return Response({'error': 'Order not found'}, status=404)

        active_stages = (
            'accepted',
            'arrived_at_shop',
            'picked_up',
            'arrived_at_buyer',
        )

        if (
            order.status in ('cancelled', 'rejected', 'delivered')
            or order.dp_status not in active_stages
            or not order.delivery_partner_id
        ):
            return Response({'tracking_available': False})

        dp = DeliveryPartner.objects.filter(
            user_id=order.delivery_partner_id
        ).first()

        if not dp or not dp.location_updated_at:
            return Response({'tracking_available': False})

        if (
            dp.current_latitude is None
            or dp.current_longitude is None
            or dp.location_updated_at < timezone.now() - timedelta(minutes=2)
        ):
            return Response({'tracking_available': False})

        return Response({
            'tracking_available': True,
            'latitude': dp.current_latitude,
            'longitude': dp.current_longitude,
            'updated_at': dp.location_updated_at.isoformat(),
            'dp_status': order.dp_status,
        })



class AddPrepTimeView(APIView):
    """POST /orders/<id>/prep-time/ {"add": 5}: the seller needs more time (one tap, no confirmation)."""
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        from datetime import timedelta as _td
        from django.utils import timezone as _tz
        vendor = getattr(request.user, 'vendor', None) if request.user.user_type == 'vendor' else None
        order = Order.objects.filter(id=order_id, vendor=vendor).first() if vendor else None
        if order is None:
            return Response({'error': 'Order not found'}, status=404)
        if order.status not in ('accepted', 'preparing') or order.dp_status in ('picked_up', 'arrived_at_buyer', 'delivered'):
            return Response({'error': 'This order is already picked up.'}, status=409)
        if order.food_ready_at:
            return Response({'error': 'You already said the food is ready.'}, status=409)
        try:
            add = int(request.data.get('add') or 5)
        except (TypeError, ValueError):
            add = 5
        add = max(1, min(add, 30))
        from .eta import ready_at as _ready
        base = max(_ready(order), _tz.now())
        order.ready_at = base + _td(minutes=add)
        order.prep_minutes = (10 if order.prep_minutes is None else order.prep_minutes) + add
        order.save(update_fields=['ready_at', 'prep_minutes', 'updated_at'])
        from .eta import estimate
        return Response({'ok': True, 'ready_at': order.ready_at.isoformat(), 'prep_minutes': order.prep_minutes,
                         'eta': estimate(order)})


class FoodReadyView(APIView):
    """POST /orders/<id>/food-ready/: the seller says the food is ready; the delivery partner is told."""
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        from django.db import transaction
        from django.utils import timezone as _tz
        vendor = getattr(request.user, 'vendor', None) if request.user.user_type == 'vendor' else None
        with transaction.atomic():
            order = (Order.objects.select_for_update(of=('self',)).filter(id=order_id, vendor=vendor).first()
                     if vendor else None)
            if order is None:
                return Response({'error': 'Order not found'}, status=404)
            first = order.food_ready_at is None
            if first:
                if order.status not in ('accepted', 'preparing') or order.dp_status in ('picked_up', 'arrived_at_buyer', 'delivered'):
                    return Response({'error': 'This order is not in the kitchen.'}, status=409)
                order.status = 'preparing'
                order.food_ready_at = order.ready_at = _tz.now()
                order.save(update_fields=['status', 'food_ready_at', 'ready_at', 'updated_at'])
        if first and order.delivery_partner_id:
            create_notification(
                user=order.delivery_partner, notif_type='food_ready', title='Food is ready',
                message=f'Order #{order.order_number.split("-")[-1]} is ready at {vendor.shop_name}. Please pick it up.',
                order=order,
            )
        return Response({'ok': True, 'order': OrderSerializer(order).data})
