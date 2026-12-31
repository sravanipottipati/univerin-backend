"""Razorpay webhook for food orders (30 Dec 2026): the buyer paid, the app closed, the order is still placed."""
import hashlib
import hmac
import json
from decimal import Decimal as D
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.models import Order, RazorpayCheckout
from users.models import User
from vendors.models import Product, Vendor

SECRET = 'whsec_test'
URL = '/api/payments/razorpay/webhook/'


@override_settings(RAZORPAY_WEBHOOK_SECRET=SECRET, DEBUG=False)
@patch('orders.views.create_notification')
@patch('orders.payment_views.get_razorpay_client')
class FoodWebhookTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000801', user_type='buyer')
        seller = User.objects.create(full_name='S', phone_number='9000000802', user_type='vendor')
        self.vendor = Vendor.objects.create(user=seller, shop_name='Shop', category='restaurant', phone_number='9', address='x',
                                            town='Town', status='approved', bank_account_number='1234567890',
                                            bank_ifsc_code='TEST0001234', latitude=D('17.3850'), longitude=D('78.4867'))
        self.meal = Product.objects.create(vendor=self.vendor, name='Meal', price=D('200.00'))
        self.client = APIClient(); self.client.force_authenticate(self.buyer)

    def checkout(self, get_client):
        get_client.return_value = MagicMock(order=MagicMock(create=MagicMock(return_value={'id': 'order_f1'})))
        r = self.client.post('/api/orders/payment/create-razorpay/', {
            'vendor_id': str(self.vendor.pk), 'delivery_address': 'a', 'delivery_latitude': 17.395, 'delivery_longitude': 78.4867,
            'items': [{'product_id': str(self.meal.pk), 'quantity': 1}]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        return RazorpayCheckout.objects.get()

    def razorpay_says(self, get_client, c, status='captured'):
        pay = {'id': 'pay_f1', 'order_id': 'order_f1', 'currency': 'INR', 'amount': c.amount_paise, 'status': status}
        get_client.return_value = MagicMock(
            order=MagicMock(fetch=MagicMock(return_value={'id': 'order_f1', 'currency': 'INR', 'amount': c.amount_paise}),
                            payments=MagicMock(return_value={'count': 1, 'items': [pay]})),
            payment=MagicMock(fetch=MagicMock(return_value=pay)))

    def hook(self, secret=SECRET, event='payment.captured'):
        body = json.dumps({'event': event, 'payload': {'payment': {'entity': {'order_id': 'order_f1', 'id': 'pay_f1'}}}}).encode()
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return APIClient().post(URL, body, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=sig)

    def test_paid_order_is_placed_once(self, get_client, _n):
        c = self.checkout(get_client)
        self.razorpay_says(get_client, c)
        self.assertEqual(self.hook().status_code, 200)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(self.hook().status_code, 200)                 # Razorpay sends again: still one order
        self.assertEqual(Order.objects.count(), 1)
        c.refresh_from_db()
        self.assertIsNotNone(c.order_id)

    def test_not_paid_or_wrong_signature_places_nothing(self, get_client, _n):
        c = self.checkout(get_client)
        self.razorpay_says(get_client, c, status='authorized')
        self.assertEqual(self.hook().status_code, 200)
        self.assertEqual(Order.objects.count(), 0)
        self.razorpay_says(get_client, c)
        self.assertEqual(self.hook(secret='wrong').status_code, 400)
        self.assertEqual(Order.objects.count(), 0)

    def test_wrong_amount_places_nothing(self, get_client, _n):
        c = self.checkout(get_client)
        self.razorpay_says(get_client, c)
        get_client.return_value.payment.fetch.return_value = {'id': 'pay_f1', 'order_id': 'order_f1', 'currency': 'INR',
                                                               'amount': c.amount_paise - 100, 'status': 'captured'}
        self.hook()
        self.assertEqual(Order.objects.count(), 0)


@override_settings(DEBUG=False, ROUGH_LOCATION_BLOCK=True, GOOGLE_MAPS_API_KEY='')
@patch('orders.views.create_notification')
@patch('orders.payment_views.get_razorpay_client')
class RoughPinCheckoutTests(TestCase):
    setUp = FoodWebhookTests.setUp

    def pay(self, lat, lng, **extra):
        from adminpanel.models import Town
        from django.core.cache import cache
        cache.clear()
        Town.objects.get_or_create(name='Town', defaults={'latitude': 17.3950, 'longitude': 78.4867})
        return self.client.post('/api/orders/payment/create-razorpay/', {
            'vendor_id': str(self.vendor.pk), 'delivery_address': 'a', 'delivery_latitude': lat, 'delivery_longitude': lng,
            'items': [{'product_id': str(self.meal.pk), 'quantity': 1}], **extra}, format='json')

    def test_town_middle_refused_real_pin_and_confirmed_work(self, get_client, _n):
        get_client.return_value = MagicMock(order=MagicMock(create=MagicMock(side_effect=[{'id': 'order_r1'}, {'id': 'order_r2'}, {'id': 'order_r3'}])))
        r = self.pay(17.3950, 78.4867)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.data['location_rough'])
        self.assertFalse(RazorpayCheckout.objects.exists())
        self.assertEqual(self.pay(17.3990, 78.4867).status_code, 200)                    # a real house, ~450 m away
        self.assertEqual(self.pay(17.3950, 78.4867, location_confirmed=True).status_code, 200)
