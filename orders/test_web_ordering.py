"""Ordering on the website (25 Dec 2026): the switch, the test numbers and the 'web' tag."""
from decimal import Decimal as D
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.models import Order, RazorpayCheckout
from users.models import User
from vendors.models import Product, Vendor


@patch('orders.views.create_notification')
@patch('orders.payment_views.get_razorpay_client')
class WebOrderingTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Web Buyer', phone_number='9000000401', user_type='buyer')
        seller = User.objects.create(full_name='Web Seller', phone_number='9000000402', user_type='vendor')
        self.vendor = Vendor.objects.create(
            user=seller, shop_name='Web Shop', category='restaurant', phone_number='9000000402',
            address='Shop', town='Town', status='approved', bank_account_number='1234567890',
            bank_ifsc_code='TEST0001234', latitude=D('17.3850'), longitude=D('78.4867'))
        self.meal = Product.objects.create(vendor=self.vendor, name='Meal', price=D('200.00'))
        self.client = APIClient()
        self.client.force_authenticate(user=self.buyer)

    def pay(self, channel='web'):
        body = {'vendor_id': str(self.vendor.pk), 'delivery_address': 'Buyer address',
                'delivery_latitude': 17.395, 'delivery_longitude': 78.4867,
                'items': [{'product_id': str(self.meal.pk), 'quantity': 1}]}
        if channel:
            body['channel'] = channel
        return self.client.post('/api/orders/payment/create-razorpay/', body, format='json')

    def razorpay(self, get_client):
        get_client.return_value = MagicMock(order=MagicMock(create=MagicMock(return_value={'id': 'order_web_1'})))

    @override_settings(WEB_ORDERING_ENABLED=False, WEB_ORDERING_TEST_PHONES=())
    def test_website_closed_by_default(self, get_client, _n):
        self.razorpay(get_client)
        res = self.pay()
        self.assertEqual(res.status_code, 403)
        self.assertTrue(res.data['web_closed'])
        self.assertFalse(RazorpayCheckout.objects.exists())

    @override_settings(WEB_ORDERING_ENABLED=False, WEB_ORDERING_TEST_PHONES=())
    def test_app_unchanged_when_website_closed(self, get_client, _n):
        self.razorpay(get_client)
        self.assertEqual(self.pay(channel=None).status_code, 200)
        self.assertEqual(RazorpayCheckout.objects.get().snapshot['channel'], 'app')

    @override_settings(WEB_ORDERING_ENABLED=False, WEB_ORDERING_TEST_PHONES=('+919000000401',))
    def test_test_number_orders_and_order_is_tagged_web(self, get_client, _n):
        self.razorpay(get_client)
        self.assertEqual(self.pay().status_code, 200)
        checkout = RazorpayCheckout.objects.get()
        self.assertEqual(checkout.snapshot['channel'], 'web')
        from orders.payment_views import _create_order_from_verified_checkout
        res = _create_order_from_verified_checkout(checkout, 'order_web_1', 'pay_web_1', self.buyer)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(Order.objects.get().channel, 'web')

    @override_settings(WEB_ORDERING_ENABLED=False, WEB_ORDERING_TEST_PHONES=('9000000401',))
    def test_status_view(self, get_client, _n):
        self.assertTrue(self.client.get('/api/orders/web/status/').data['ordering'])
        anon = APIClient()
        self.assertFalse(anon.get('/api/orders/web/status/').data['ordering'])
        anon.credentials(HTTP_AUTHORIZATION='Bearer broken')
        self.assertEqual(anon.get('/api/orders/web/status/').status_code, 200)
        with self.settings(WEB_ORDERING_ENABLED=True):
            self.assertTrue(APIClient().get('/api/orders/web/status/').data['ordering'])


class WebTrackingPointsTests(TestCase):
    def test_buyer_sees_points_shop_does_not(self):
        buyer = User.objects.create(full_name='B', phone_number='9000000411', user_type='buyer')
        seller = User.objects.create(full_name='S', phone_number='9000000412', user_type='vendor')
        shop = Vendor.objects.create(user=seller, shop_name='P Shop', category='restaurant', phone_number='9000000412', address='x',
                                     town='T', status='approved', latitude=D('17.385'), longitude=D('78.4867'))
        o = Order.objects.create(buyer=buyer, vendor=shop, total_amount=D('100'), delivery_address='x',
                                 delivery_latitude=D('17.395'), delivery_longitude=D('78.4867'))
        c = APIClient(); c.force_authenticate(buyer)
        d = c.get(f'/api/orders/{o.id}/').data
        self.assertEqual((d['delivery_point']['lat'], d['shop_point']['lng']), (17.395, 78.4867))
        c.force_authenticate(seller)
        self.assertNotIn('delivery_point', c.get(f'/api/orders/{o.id}/').data)
