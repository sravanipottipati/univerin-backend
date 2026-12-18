"""Accept starts the cooking; the seller then says the food is ready (founder, 18 Dec 2026)."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.buyer_cancel import cancel_mode
from orders.models import Notification, Order
from vendors.models import Vendor


class FoodReadyTests(TestCase):
    def setUp(self):
        make = get_user_model().objects.create_user
        self.buyer = make(phone_number='9000000801', full_name='Buyer', user_type='buyer')
        self.seller = make(phone_number='9000000802', full_name='Seller', user_type='vendor')
        self.partner = make(phone_number='9000000803', full_name='Partner', user_type='delivery_partner')
        other = make(phone_number='9000000804', full_name='Other', user_type='vendor')
        shop = dict(category='restaurant', address='A', town='T')
        self.vendor = Vendor.objects.create(user=self.seller, shop_name='Shop', phone_number='9000000802', **shop)
        Vendor.objects.create(user=other, shop_name='Other', phone_number='9000000804', **shop)
        self.order = Order.objects.create(order_number='UNI-261218-SH001', buyer=self.buyer, vendor=self.vendor,
                                          status='placed', total_amount=100, platform_fee=10, delivery_address='B')
        self.api = APIClient()
        self.api.force_authenticate(self.seller)
        self.other = other

    def post(self, path, body=None):
        return self.api.post(f'/api/orders/{self.order.id}/{path}/', body or {}, format='json')

    def accept(self):
        with patch('orders.views.create_next_delivery_offer') as dispatch:
            r = self.post('status', {'status': 'accepted', 'prep_minutes': 20})
        self.order.refresh_from_db()
        return r, dispatch

    def test_accept_goes_straight_to_preparing(self):
        r, dispatch = self.accept()
        self.assertEqual(r.status_code, 200)
        self.assertEqual((self.order.status, self.order.prep_minutes), ('preparing', 20))
        self.assertIsNotNone(self.order.accepted_at)
        dispatch.assert_called_once()
        self.assertEqual(cancel_mode(self.order), 'support')
        self.assertEqual(self.accept()[0].status_code, 409)   # a second tap changes nothing

    def test_food_ready_tells_the_partner_once(self):
        self.accept()
        Order.objects.filter(pk=self.order.pk).update(delivery_partner=self.partner, dp_status='accepted')
        self.assertEqual(self.post('food-ready').status_code, 200)
        self.order.refresh_from_db()
        first = self.order.food_ready_at
        self.assertEqual((self.order.status, self.order.ready_at), ('preparing', first))
        r = self.post('food-ready')
        self.order.refresh_from_db()
        self.assertEqual((r.status_code, self.order.food_ready_at), (200, first))
        self.assertEqual(r.data['order']['eta']['ready_in_minutes'], 0)
        self.assertEqual(Notification.objects.filter(user=self.partner, type='food_ready').count(), 1)
        self.assertEqual(self.post('prep-time', {'add': 5}).status_code, 409)

    def test_works_for_orders_accepted_before_this_change(self):
        Order.objects.filter(pk=self.order.pk).update(status='accepted')
        self.assertEqual(self.post('food-ready').status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'preparing')

    def test_refused_when_not_in_the_kitchen_or_not_this_shop(self):
        self.assertEqual(self.post('food-ready').status_code, 409)
        self.accept()
        Order.objects.filter(pk=self.order.pk).update(status='dispatched', dp_status='picked_up')
        self.assertEqual(self.post('food-ready').status_code, 409)
        for user in (self.other, self.buyer):
            self.api.force_authenticate(user)
            self.assertEqual(self.post('food-ready').status_code, 404)


class NoCashOnDeliveryTests(TestCase):
    def setUp(self):
        self.buyer = get_user_model().objects.create_user(phone_number='9000000811', full_name='B', user_type='buyer')
        self.api = APIClient()
        self.api.force_authenticate(self.buyer)
        self.body = {'vendor_id': '11111111-1111-4111-8111-111111111111', 'payment_mode': 'cod', 'delivery_address': 'B',
                     'client_request_id': '22222222-2222-4222-8222-222222222222',
                     'items': [{'product_id': '33333333-3333-4333-8333-333333333333', 'quantity': 1}]}

    @override_settings(COD_ENABLED=False)
    def test_cod_is_refused(self):
        r = self.api.post('/api/orders/place/', self.body, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('online payment', r.data['error'])

    def test_switch_brings_it_back(self):
        r = self.api.post('/api/orders/place/', self.body, format='json')
        self.assertEqual(r.status_code, 404)   # past the COD check: this shop does not exist
