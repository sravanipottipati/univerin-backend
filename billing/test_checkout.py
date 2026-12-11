"""Billing phase 1: the engine connected to COD and online checkout, behind the switch."""
import uuid
from decimal import Decimal as D
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from billing.models import OrderPricingBreakdown
from orders.models import Order, OrderItem, RazorpayCheckout
from users.models import User
from vendors.models import Product, Vendor
from vendors.serializers import calculate_distance

SHOP = (D('17.3850'), D('78.4867'))
BUYER = (17.412, 78.4867)       # about 3 km north of the shop


class BillingCheckoutTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Bill Buyer', phone_number='9000000301', user_type='buyer')
        seller = User.objects.create(full_name='Bill Seller', phone_number='9000000302', user_type='vendor')
        self.vendor = Vendor.objects.create(
            user=seller, shop_name='Bill Shop', category='restaurant', phone_number='9000000302',
            address='Shop', town='Town', status='approved', bank_account_number='1234567890',
            bank_ifsc_code='TEST0001234', latitude=SHOP[0], longitude=SHOP[1])
        self.meal = Product.objects.create(vendor=self.vendor, name='Meal', price=D('300.00'),
                                           gst_percentage=D('5'), gst_pricing_mode='exclusive')
        self.thali = Product.objects.create(vendor=self.vendor, name='Thali', price=D('315.00'),
                                            gst_percentage=D('5'), gst_pricing_mode='inclusive')
        self.client = APIClient()
        self.client.force_authenticate(user=self.buyer)
        km = calculate_distance(BUYER[0], BUYER[1], float(SHOP[0]), float(SHOP[1]))
        assert 2 < km < 4, km

    def cod_payload(self, product):
        return {
            'vendor_id': str(self.vendor.pk), 'client_request_id': str(uuid.uuid4()),
            'delivery_address': 'Buyer address', 'delivery_latitude': BUYER[0],
            'delivery_longitude': BUYER[1], 'payment_mode': 'cod',
            'items': [{'product_id': str(product.pk), 'quantity': 1}],
        }

    @patch('orders.views.create_notification')
    def test_switch_off_keeps_todays_pricing(self, _n):
        res = self.client.post('/api/orders/place/', self.cod_payload(self.meal), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get()
        self.assertEqual(order.commission_rate, D('20'))
        self.assertFalse(OrderPricingBreakdown.objects.exists())

    @override_settings(BILLING_V2_ENABLED=True)
    @patch('orders.views.create_notification')
    def test_cod_order_uses_new_engine(self, _n):
        res = self.client.post('/api/orders/place/', self.cod_payload(self.meal), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get()
        self.assertEqual(order.total_amount, D('359.80'))
        self.assertEqual(order.delivery_fee, D('30.00'))
        self.assertEqual(order.gst_on_delivery, D('3.00'))
        self.assertEqual(order.commission_rate, D('10'))
        self.assertEqual(order.commission_amount, D('30.00'))
        b = order.pricing_breakdown
        self.assertEqual(b.restaurant_settlement, D('234.60'))
        self.assertEqual(b.partner_compensation, D('60.00'))
        item = OrderItem.objects.get()
        self.assertEqual(item.price, D('300.00'))
        self.assertEqual(item.gst_pricing_mode_at_purchase, 'exclusive')

    @override_settings(BILLING_V2_ENABLED=True)
    @patch('orders.views.create_notification')
    def test_gst_inclusive_menu_price_is_converted(self, _n):
        res = self.client.post('/api/orders/place/', self.cod_payload(self.thali), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        b = Order.objects.get().pricing_breakdown
        self.assertEqual(b.food_value, D('300.00'))
        self.assertEqual(b.restaurant_gst, D('15.00'))     # customer still pays 315 for food

    def test_quote_when_off(self):
        res = self.client.post('/api/billing/quote/', {}, format='json')
        self.assertEqual(res.data, {'enabled': False})

    @override_settings(BILLING_V2_ENABLED=True)
    def test_quote_when_on(self):
        payload = self.cod_payload(self.meal)
        res = self.client.post('/api/billing/quote/', payload, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['breakdown']['customer_total'], '359.80')
        self.assertEqual(res.data['amount_paise'], 35980)

    @override_settings(BILLING_V2_ENABLED=True)
    def test_quote_beyond_6km(self):
        payload = self.cod_payload(self.meal)
        payload['delivery_latitude'] = 17.50
        res = self.client.post('/api/billing/quote/', payload, format='json')
        self.assertEqual(res.status_code, 400)

    @override_settings(BILLING_V2_ENABLED=True)
    @patch('orders.views.create_notification')
    @patch('orders.payment_views.get_razorpay_client')
    def test_online_order_uses_new_engine(self, get_client, _n):
        get_client.return_value = MagicMock(order=MagicMock(create=MagicMock(return_value={'id': 'order_bill_1'})))
        payload = self.cod_payload(self.meal)
        payload.pop('payment_mode'); payload.pop('client_request_id')
        res = self.client.post('/api/orders/payment/create-razorpay/', payload, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['amount'], 35980)

        checkout = RazorpayCheckout.objects.get()
        self.assertEqual(checkout.snapshot['billing']['customer_total'], '359.80')

        from orders.payment_views import _create_order_from_verified_checkout
        res = _create_order_from_verified_checkout(checkout, 'order_bill_1', 'pay_bill_1', self.buyer)
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get()
        self.assertEqual(order.total_amount, D('359.80'))
        self.assertEqual(order.commission_amount, D('30.00'))
        self.assertEqual(order.pricing_breakdown.restaurant_settlement, D('234.60'))
