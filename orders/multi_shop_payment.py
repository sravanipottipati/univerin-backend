"""Multi-shop cart, step 2: one online payment, one separate order per shop.

create   price check again, then one Razorpay order for the whole cart.
confirm  after the payment: checks the signature, then creates all the orders.
recover  the same without the signature, when the phone lost the network.
detail   the checkout with all its orders.

All the orders are created together or not at all, and only once. Only `create`
needs the switch: once a buyer has paid, the rest must work even if it is off.
The single-shop payment (payment_views.py) is separate and unchanged.
"""
import hashlib
import hmac
import json
import logging
import os
import uuid
from decimal import Decimal

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from orders.models import MultiShopCheckout, Order, OrderItem, generate_order_number

logger = logging.getLogger(__name__)
CLOSED = ('cancelled', 'rejected')
CONFIRM_TRIES = 3


class PaymentProblem(Exception):
    """`http` is the response code; everything in `extra` (such as status='pending') goes to the app."""
    def __init__(self, message, http=409, **extra):
        super().__init__(message)
        self.http, self.extra = http, extra

    def response(self):
        return Response({'error': str(self), **self.extra}, status=self.http)


# ── what the app sees ────────────────────────────────────────────────────────

def overall_status(checkout, orders):
    """Read from the orders each time; it never changes any of them."""
    if checkout.status != 'confirmed':
        return 'awaiting_payment'
    states = [o.status for o in orders]
    if all(s in CLOSED for s in states):
        return 'cancelled'
    return 'completed' if all(s in CLOSED or s == 'delivered' for s in states) else 'active'


def checkout_json(checkout):
    from orders.serializers import OrderSerializer
    orders = list(checkout.orders.select_related('vendor', 'buyer').order_by('created_at'))
    return {
        'checkout_id': str(checkout.id), 'status': overall_status(checkout, orders),
        'razorpay_order_id': checkout.razorpay_order_id, 'amount': checkout.amount_paise,
        'platform_fee': str(checkout.platform_fee), 'platform_gst': str(checkout.platform_gst),
        'platform_fee_returned': checkout.platform_fee_returned,
        'delivery_address': checkout.delivery_address, 'created_at': checkout.created_at.isoformat(),
        'orders': OrderSerializer(orders, many=True).data,
    }


def _payment_json(checkout):
    return {'checkout_id': str(checkout.id), 'razorpay_order_id': checkout.razorpay_order_id,
            'amount': checkout.amount_paise, 'currency': 'INR', 'key_id': os.environ.get('RAZORPAY_KEY_ID', '')}


# ── create ───────────────────────────────────────────────────────────────────

def _shop_snapshot(part, notes):
    """Everything needed to create this shop's order later, at exactly this price."""
    c = part['checkout']
    return {
        'vendor_id': str(part['vendor'].pk), 'notes': notes,
        'items': [{
            'product_id': str(i['product'].pk), 'variant_id': str(i['variant'].pk) if i['variant'] else None,
            'quantity': i['quantity'], 'price': str(i['price']), 'gst_rate': str(i['gst_rate']),
            'customisation': i.get('customisation') or [], 'pricing_mode': i['pricing_mode'],
        } for i in c['items']],
        'subtotal': str(c['subtotal']), 'total': str(c['total']),
        'billing': c['billing'], 'billing_config_id': c['billing_config_id'],
    }


def _start_razorpay(checkout):
    """Give the checkout its one Razorpay order (kept if it already has one)."""
    from orders.payment_views import get_razorpay_client
    if checkout.razorpay_order_id:
        return
    try:
        made = get_razorpay_client().order.create({
            'amount': checkout.amount_paise, 'currency': 'INR', 'receipt': str(checkout.id)})
        # Two taps at the same moment: the first one saved wins.
        MultiShopCheckout.objects.filter(pk=checkout.pk, razorpay_order_id__isnull=True).update(razorpay_order_id=made['id'])
    except Exception:
        logger.exception('Unable to create the multi-shop Razorpay order')
        raise PaymentProblem('Unable to create payment order. Please try again.', 503)
    checkout.refresh_from_db()


def _request_hash(data):
    keys = ('shops', 'delivery_address', 'delivery_latitude', 'delivery_longitude', 'receiver_phone', 'expected_amount_paise')
    return hashlib.sha256(json.dumps({k: data.get(k) for k in keys}, sort_keys=True, default=str).encode()).hexdigest()


def _same_request(checkout, request_hash):
    if checkout.snapshot.get('request_hash') != request_hash:
        raise PaymentProblem('This request was already used for a different cart. Please start again.')
    if checkout.status == 'confirmed':
        return Response({'already_paid': True, **checkout_json(checkout)})
    _start_razorpay(checkout)
    return Response(_payment_json(checkout))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_multi_payment(request):
    """POST {client_request_id, expected_amount_paise, shops: [{vendor_id, items, coupon_code?, notes?}],
    delivery_address, delivery_latitude, delivery_longitude, receiver_phone?}.

    expected_amount_paise is the total the buyer agreed to. If a price, a shop or
    an offer changed, nothing is created and the new price check is returned.
    """
    from adminpanel.models import BuyerHold
    from billing.multi_shop import MultiShopError, buyer_view, multi_shop_enabled, price_shops
    from orders.receiver_phone import clean_receiver_phone
    from users.play_review_otp import is_restricted_review_account

    user, data = request.user, request.data
    if user.user_type != 'buyer':
        return Response({'error': 'Only buyers can place orders'}, status=403)
    if is_restricted_review_account(user.phone_number):
        return Response({'error': 'Review accounts cannot initiate real payments'}, status=403)
    if BuyerHold.objects.filter(user_id=user.id).exists():
        return Response({'error': 'Your account is on hold. Please contact UNIVERIN support from Help.'}, status=403)
    if not multi_shop_enabled(user):
        return Response({'error': 'Ordering from many shops together is not available yet.'}, status=403)

    try:
        request_id = uuid.UUID(str(data.get('client_request_id')))
    except ValueError:
        return Response({'error': 'A request ID is required.'}, status=400)
    expected = data.get('expected_amount_paise')
    if isinstance(expected, bool) or not isinstance(expected, int):
        return Response({'error': 'The agreed amount is required.'}, status=400)
    address = data.get('delivery_address')
    if not isinstance(address, str) or not address.strip():
        return Response({'error': 'A delivery address is required.'}, status=400)
    try:
        receiver_phone = clean_receiver_phone(data.get('receiver_phone'))
    except ValueError as exc:
        return Response({'error': str(exc)}, status=400)

    request_hash = _request_hash(data)
    mine = MultiShopCheckout.objects.filter(buyer=user, client_request_id=request_id)
    try:
        earlier = mine.first()
        if earlier:
            return _same_request(earlier, request_hash)
        from .rough_location import refuse
        problem = refuse(data.get('delivery_latitude'), data.get('delivery_longitude'), data.get('location_confirmed'))
        if problem:
            return Response(problem, status=400)
        try:
            priced = price_shops(data.get('shops'), data.get('delivery_latitude'), data.get('delivery_longitude'), user)
        except MultiShopError as exc:
            return Response({'error': str(exc)}, status=400)
        if not priced['ok'] or priced['amount_paise'] != expected:
            message = ('The total has changed. Please check it and agree again.' if priced['ok']
                       else 'One of the shops cannot take this order now. Please check your cart.')
            return Response({'error': message, 'changed': True, 'quote': buyer_view(priced)}, status=409)

        snapshot = {'request_hash': request_hash, 'shops': [
            _shop_snapshot(part, str(shop.get('notes') or '')) for part, shop in zip(priced['parts'], data['shops'])]}
        try:
            with transaction.atomic():
                checkout = MultiShopCheckout.objects.create(
                    buyer=user, client_request_id=request_id, delivery_address=address.strip(),
                    delivery_latitude=float(data['delivery_latitude']), delivery_longitude=float(data['delivery_longitude']),
                    receiver_phone=receiver_phone, amount_paise=priced['amount_paise'],
                    platform_fee=priced['platform_fee'], platform_gst=priced['platform_gst'],
                    snapshot=json.loads(json.dumps(snapshot, cls=DjangoJSONEncoder)))
        except IntegrityError:      # the same tap arrived twice together
            return _same_request(mine.get(), request_hash)
        _start_razorpay(checkout)
        return Response(_payment_json(checkout))
    except PaymentProblem as exc:
        return exc.response()


# ── confirm and recover ──────────────────────────────────────────────────────

def _captured_payment_id(checkout):
    """The one captured payment of this checkout, as Razorpay itself reports it."""
    from orders.payment_views import get_razorpay_client
    rid = checkout.razorpay_order_id
    try:
        client = get_razorpay_client()
        remote, result = client.order.fetch(rid), client.order.payments(rid)
        payments = result['items']
        matches = (remote.get('id') == rid and remote.get('currency') == 'INR'
                   and int(remote.get('amount')) == checkout.amount_paise
                   and int(result.get('count', -1)) == len(payments) < 10
                   and all(p.get('order_id') == rid and p.get('currency') == 'INR'
                           and int(p.get('amount')) == checkout.amount_paise for p in payments))
    except Exception:
        logger.exception('Unable to verify the multi-shop payment')
        raise PaymentProblem('Payment verification temporarily unavailable. Do not pay again.', 503,
                             status='verification_unavailable')
    if not matches:
        raise PaymentProblem('Payment details do not match. Please contact support.', status='verification_unavailable')
    captured = [p for p in payments if p.get('status') == 'captured']
    if len(captured) > 1:
        raise PaymentProblem('More than one payment was found. Do not pay again. Please contact support.',
                             status='verification_unavailable')
    if captured and captured[0].get('id'):
        return captured[0]['id']
    if any(p.get('status') != 'failed' for p in payments):
        raise PaymentProblem('Payment is still processing. Do not pay again.', status='pending')
    raise PaymentProblem('No completed payment was found.', status='unpaid')


def _create_shop_order(checkout, shop, payment_id):
    """One shop's order, at the saved price. The platform fee stays on the checkout."""
    from billing.checkout import commission_rate, order_fields, save_for_order
    from vendors.models import Product, ProductVariant, Vendor

    vendor = Vendor.objects.select_related('user').get(pk=shop['vendor_id'])
    subtotal = Decimal(shop['subtotal'])
    order = Order.objects.create(
        order_number=generate_order_number(vendor=vendor), buyer=checkout.buyer, vendor=vendor, multi_checkout=checkout,
        subtotal=subtotal, platform_fee=Decimal('0.00'), total_amount=Decimal(shop['total']),
        commission_rate=commission_rate(shop['billing_config_id'], shop['billing']),
        tcs_amount=(subtotal * Decimal('0.01')).quantize(Decimal('0.01')),      # as on a single-shop order
        **order_fields(shop['billing']),
        delivery_address=checkout.delivery_address, delivery_latitude=checkout.delivery_latitude,
        delivery_longitude=checkout.delivery_longitude, receiver_phone=checkout.receiver_phone,
        instructions=shop['notes'], payment_mode='online', payment_status='paid',
        razorpay_order_id=checkout.razorpay_order_id, razorpay_payment_id=payment_id, status='placed')
    for item in shop['items']:
        product = Product.objects.get(pk=item['product_id'], vendor=vendor)
        variant = ProductVariant.objects.filter(pk=item['variant_id'], product=product).first() if item['variant_id'] else None
        OrderItem.objects.create(
            order=order, product=product, variant=variant, quantity=item['quantity'], price=Decimal(item['price']),
            gst_rate_at_purchase=Decimal(item['gst_rate']), gst_pricing_mode_at_purchase=item['pricing_mode'],
            customisation=item['customisation'])
    save_for_order(order, shop['billing'], shop['billing_config_id'])
    return order


@transaction.atomic
def create_orders(checkout_id, payment_id):
    """Create every shop's order for a verified payment. Returns (checkout, created now?)."""
    checkout = (MultiShopCheckout.objects.select_for_update(of=('self',)).select_related('buyer').get(pk=checkout_id))
    if checkout.status == 'confirmed':
        if checkout.razorpay_payment_id != payment_id:
            raise PaymentProblem('Payment mismatch')
        return checkout, False
    if Order.objects.filter(razorpay_payment_id=payment_id).exists():
        raise PaymentProblem('Payment already associated with another order')
    shops = checkout.snapshot['shops']
    total = sum((Decimal(s['total']) for s in shops), checkout.platform_fee + checkout.platform_gst)
    if int(total * 100) != checkout.amount_paise:
        raise PaymentProblem('Checkout amount mismatch')

    orders = [_create_shop_order(checkout, shop, payment_id) for shop in shops]
    checkout.status, checkout.razorpay_payment_id = 'confirmed', payment_id
    checkout.save(update_fields=['status', 'razorpay_payment_id', 'updated_at'])
    transaction.on_commit(lambda: _notify(checkout, orders))
    return checkout, True


def _notify(checkout, orders):
    from orders.views import create_notification
    for order in orders:      # each shop hears only about its own order
        create_notification(user=order.vendor.user, notif_type='new_order', title='New Order Received',
                            message=f'Order #{order.order_number.split("-")[-1]} received for ₹{order.subtotal}', order=order)
        create_notification(user=checkout.buyer, notif_type='order_placed', title='Order Placed Successfully',
                            message=f'Your order from {order.vendor.shop_name} has been placed! It will arrive separately.',
                            order=order)


def _confirmed(checkout, payment_id):
    for attempt in range(CONFIRM_TRIES):
        try:
            saved, created = create_orders(checkout.pk, payment_id)
            return Response(checkout_json(saved), status=201 if created else 200)
        except PaymentProblem as exc:
            return exc.response()
        except IntegrityError:
            # Another order took the same order number at that moment: nothing was saved, try again.
            logger.warning('Multi-shop confirmation conflict (try %s)', attempt + 1, exc_info=True)
        except Exception:
            logger.exception('Multi-shop confirmation failed')
            break
    return Response({'error': 'Unable to confirm payment. Do not pay again; please retry.'}, status=503)


def _find(request, **where):
    from django.core.exceptions import ValidationError
    try:
        return MultiShopCheckout.objects.get(buyer=request.user, **where)
    except (MultiShopCheckout.DoesNotExist, ValidationError, ValueError, TypeError):
        raise PaymentProblem('Checkout not found', 404)


def _razorpay_order_id(request):
    value = request.data.get('razorpay_order_id')
    if not isinstance(value, str) or not value.strip():
        raise PaymentProblem('razorpay_order_id is required', 400)
    return value


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def confirm_multi_payment(request):
    """POST the three values Razorpay gives the app after payment. Safe to repeat."""
    try:
        order_id = _razorpay_order_id(request)
        payment_id, signature = request.data.get('razorpay_payment_id'), request.data.get('razorpay_signature')
        if not all(isinstance(v, str) and v.strip() for v in (payment_id, signature)):
            raise PaymentProblem('Missing payment details', 400)
        checkout = _find(request, razorpay_order_id=order_id)
        secret = os.environ.get('RAZORPAY_KEY_SECRET', '')
        if not secret:
            raise PaymentProblem('Payment verification unavailable', 503)
        good = hmac.new(secret.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good.encode(), signature.encode()):
            raise PaymentProblem('Invalid payment signature', 400)
        if checkout.status != 'confirmed' and _captured_payment_id(checkout) != payment_id:
            raise PaymentProblem('Payment mismatch')
    except PaymentProblem as exc:
        return exc.response()
    return _confirmed(checkout, payment_id)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def recover_multi_payment(request):
    """POST {razorpay_order_id}: ask Razorpay whether it was paid, and create the orders if so."""
    try:
        checkout = _find(request, razorpay_order_id=_razorpay_order_id(request))
        payment_id = checkout.razorpay_payment_id if checkout.status == 'confirmed' else _captured_payment_id(checkout)
    except PaymentProblem as exc:
        return exc.response()
    return _confirmed(checkout, payment_id)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def multi_checkout_detail(request, checkout_id):
    try:
        return Response(checkout_json(_find(request, pk=checkout_id)))
    except PaymentProblem as exc:
        return exc.response()


# ── refunds (used by refund_service.py) ──────────────────────────────────────

def refund_for(order):
    """(amount in paise, payment id) to return for one shop's cancelled order.

    Only that shop's part. When every other shop of the payment is also closed,
    the platform fee goes back with it (founder, 17 Dec 2026). The checkout row is
    locked, so shops cancelling together are handled one by one. Call it once per
    order, inside the transaction that saves the refund.
    """
    from orders.models import Refund
    from orders.refund_service import RefundError

    checkout = MultiShopCheckout.objects.select_for_update().get(pk=order.multi_checkout_id)
    if checkout.status != 'confirmed' or not checkout.razorpay_payment_id:
        raise RefundError('The multi-shop payment is not confirmed.')
    amount = int(order.total_amount * 100)
    others = checkout.orders.exclude(pk=order.pk)
    if not checkout.platform_fee_returned and not others.exclude(status__in=CLOSED).exists():
        amount += int((checkout.platform_fee + checkout.platform_gst) * 100)
        checkout.platform_fee_returned = True
        checkout.save(update_fields=['platform_fee_returned', 'updated_at'])
    already = sum(_refund_paise(r) for r in Refund.objects.filter(order__in=others).select_related('admin_decision'))
    if amount <= 0 or already + amount > checkout.amount_paise:
        raise RefundError('The refunds would be more than the buyer paid.')
    return amount, checkout.razorpay_payment_id


def _refund_paise(refund):
    """Money this refund has returned or will return."""
    if refund.processing_state != 'not_started':
        return refund.amount_paise or 0
    decision = getattr(refund, 'admin_decision', None)
    return int(decision.amount * 100) if decision and decision.stage in ('approved', 'paid') else 0


def payment_allows_refund(payment, refund):
    """Razorpay's own numbers, just before sending one shop's part.

    The payment must be the whole checkout, and the money already returned must not
    be more than the other shops' refunds that we know about. Anything else (for
    example a refund made by hand on the Razorpay website) goes to a person.
    """
    from orders.models import Refund
    checkout = refund.order.multi_checkout
    others = Refund.objects.filter(order__multi_checkout=checkout).exclude(pk=refund.pk).select_related('admin_decision')
    known = sum(_refund_paise(r) for r in others)
    returned = payment.get('amount_refunded') or 0
    return (payment.get('amount') == checkout.amount_paise and returned <= known
            and returned + refund.amount_paise <= checkout.amount_paise)
