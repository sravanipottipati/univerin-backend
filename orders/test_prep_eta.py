"""Seller prep time on accept, +5 min, ETA for buyers, distances for partners (founder, 13 Dec 2026)."""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from orders.eta import estimate, route_for_partner
from orders.models import Order
from users.models import User
from vendors.models import Vendor


class PrepEtaTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(full_name='O', phone_number='9960000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number='9', address='x',
                                          town='Kodur', status='approved', latitude=D('14.0000'), longitude=D('79.0000'))
        self.buyer = User.objects.create(full_name='B', phone_number='9960000002', user_type='buyer')
        # About 2.2 km north of the shop.
        self.order = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('300'), subtotal=D('250'),
                                          delivery_address='x', delivery_latitude=14.02, delivery_longitude=79.0)
        self.c = APIClient(); self.c.force_authenticate(self.owner)

    @patch('orders.views.create_next_delivery_offer')
    @patch('orders.views.create_notification')
    def test_accept_with_prep_time_and_add_five(self, _n, offer):
        r = self.c.post(f'/api/orders/{self.order.id}/status/', {'status': 'accepted', 'prep_minutes': 15}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        offer.assert_called_once()                                   # partner offer starts by itself on accept
        self.order.refresh_from_db()
        self.assertEqual(self.order.prep_minutes, 15)
        self.assertAlmostEqual((self.order.ready_at - timezone.now()).total_seconds() / 60, 15, delta=1)
        before = self.order.ready_at
        r = self.c.post(f'/api/orders/{self.order.id}/prep-time/', {'add': 5}, format='json')
        self.assertEqual(r.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.prep_minutes, 20)
        self.assertAlmostEqual((self.order.ready_at - before).total_seconds() / 60, 5, delta=0.1)
        # ETA = ready (≈20 min) + 2.2 km × 3 min + 3 min handover ≈ 30 min
        e = estimate(self.order)
        self.assertTrue(28 <= e['eta_minutes'] <= 32, e)
        self.assertTrue(19 <= e['ready_in_minutes'] <= 20, e)

    @patch('orders.views.create_next_delivery_offer')
    @patch('orders.views.create_notification')
    def test_default_ten_minutes(self, _n, _o):
        self.c.post(f'/api/orders/{self.order.id}/status/', {'status': 'accepted'}, format='json')
        self.order.refresh_from_db()
        self.assertEqual(self.order.prep_minutes, 10)

    def test_partner_route_and_far_partner_delays_eta(self):
        dpu = User.objects.create(full_name='R', phone_number='9960000003', user_type='delivery_partner')
        DeliveryPartner.objects.create(user=dpu, status='approved', current_latitude=13.95, current_longitude=79.0)  # ~5.6 km away
        Order.objects.filter(pk=self.order.pk).update(status='accepted', ready_at=timezone.now() + timedelta(minutes=5),
                                                      prep_minutes=5, delivery_partner=dpu, dp_status='accepted')
        self.order.refresh_from_db()
        r = route_for_partner(self.order, dpu)
        self.assertEqual((r['to_shop_km'], r['shop_to_buyer_km']), (5.6, 2.2))
        self.assertGreater(r['to_customer_km'], 0)
        # After pickup the distance left follows the partner, not the shop.
        DeliveryPartner.objects.filter(user=dpu).update(current_latitude=self.order.delivery_latitude, current_longitude=self.order.delivery_longitude)
        self.assertEqual(route_for_partner(self.order, User.objects.get(pk=dpu.pk))['to_customer_km'], 0.0)
        DeliveryPartner.objects.filter(user=dpu).update(current_latitude=None)
        self.assertIsNone(route_for_partner(self.order, User.objects.get(pk=dpu.pk))['to_customer_km'])
        DeliveryPartner.objects.filter(user=dpu).update(current_latitude=13.95, current_longitude=79.0)
        self.assertTrue(4 <= r['ready_in_minutes'] <= 5)
        e = estimate(self.order)                                      # partner needs ~17 min to reach the shop
        self.assertTrue(26 <= e['eta_minutes'] <= 28, e)

    def test_other_shop_cannot_add_time(self):
        other = User.objects.create(full_name='X', phone_number='9960000009', user_type='vendor')
        Vendor.objects.create(user=other, shop_name='X', category='restaurant', phone_number='9', address='x', town='K')
        c = APIClient(); c.force_authenticate(other)
        self.assertEqual(c.post(f'/api/orders/{self.order.id}/prep-time/', {'add': 5}, format='json').status_code, 404)


class ProductPrepTimeTests(TestCase):
    """Preparation time saved on products (founder, 15 Dec 2026)."""

    setUp = PrepEtaTests.setUp

    def add_item(self, name, minutes):
        from orders.models import OrderItem
        from vendors.models import Product
        p = Product.objects.create(vendor=self.shop, name=name, price=D('100'), prep_minutes=minutes)
        OrderItem.objects.create(order=self.order, product=p, quantity=1, price=D('100'))
        return p

    @patch('orders.views.create_next_delivery_offer')
    @patch('orders.views.create_notification')
    def test_slowest_item_is_the_default(self, _n, _o):
        self.add_item('Juice', 0); self.add_item('Biryani', 45); self.add_item('Old item', None)
        row = self.c.get('/api/orders/vendor/').data['orders'][0]
        self.assertEqual(row['suggested_prep_minutes'], 45)
        self.assertIsNone(row['partner_phone'])
        self.c.post(f'/api/orders/{self.order.id}/status/', {'status': 'accepted'}, format='json')
        self.order.refresh_from_db()
        self.assertEqual(self.order.prep_minutes, 45)

    @patch('orders.views.create_next_delivery_offer')
    @patch('orders.views.create_notification')
    def test_readily_available(self, _n, _o):
        self.add_item('Juice', 0)
        self.c.post(f'/api/orders/{self.order.id}/status/', {'status': 'accepted', 'prep_minutes': 0}, format='json')
        self.order.refresh_from_db()
        self.assertEqual(self.order.prep_minutes, 0)
        self.assertLessEqual(self.order.ready_at, timezone.now())

    def test_saved_from_product_form(self):
        p = self.add_item('Dosa', None)
        url = f'/api/vendors/products/{p.id}/'
        r = self.c.patch(url, {'prep_minutes': '15'}, format='multipart')
        self.assertEqual((r.status_code, r.data['product']['prep_minutes']), (200, 15), r.data)
        self.assertEqual(self.c.patch(url, {'prep_minutes': '500'}, format='multipart').status_code, 400)
