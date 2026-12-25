"""Share live tracking with family (25 Dec 2026)."""
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor

from .models import Order, OrderItem


@override_settings(SHARE_TRACKING_ENABLED=False, SHARE_TRACKING_TEST_PHONES=('9000000961',))
class ShareTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Ravi', phone_number='9000000961', user_type='buyer')
        u = User.objects.create(full_name='S', phone_number='9000000962', user_type='vendor')
        shop = Vendor.objects.create(user=u, shop_name='Share Shop', category='restaurant', phone_number='9000000962', address='x', town='T',
                                     status='approved', latitude=D('17.385'), longitude=D('78.4867'))
        self.o = Order.objects.create(buyer=self.buyer, vendor=shop, total_amount=D('480'), delivery_address='12 Gandhi Nagar',
                                      delivery_latitude=D('17.395'), delivery_longitude=D('78.4867'), status='accepted',
                                      receiver_phone='9876543210', receiver_name='Amma', delivery_otp='482716')
        OrderItem.objects.create(order=self.o, product=Product.objects.create(vendor=shop, name='Biryani', price=D('240')), quantity=2, price=D('240'))
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def share(self):
        return self.c.post(f'/api/orders/{self.o.id}/share/')

    def test_link_shows_progress_but_nothing_private(self):
        r = self.share()
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['url'].startswith('https://univerin.in/t/'))
        self.assertEqual(self.share().data['token'], r.data['token'])                 # same link again
        d = APIClient().get(f"/api/orders/track/{r.data['token']}/").data
        self.assertEqual((d['shop_name'], d['receiver_name'], d['items'][0]), ('Share Shop', 'Amma', {'name': 'Biryani', 'quantity': 2}))
        self.assertIsNone(d['delivery_code'])                                            # not before pickup
        text = str(d)
        for private in ('480', '9876543210', '9000000961', 'Ravi', 'Gandhi', 'razorpay'):
            self.assertNotIn(private, text)
        Order.objects.filter(pk=self.o.pk).update(dp_status='picked_up', status='dispatched')
        self.assertEqual(APIClient().get(f"/api/orders/track/{r.data['token']}/").data['delivery_code'], '482716')

    def test_only_the_buyer_and_link_ends_after_delivery(self):
        other = APIClient(); other.force_authenticate(User.objects.create(full_name='X', phone_number='9000000969', user_type='buyer'))
        self.assertEqual(other.post(f'/api/orders/{self.o.id}/share/').status_code, 403)    # not on the test list
        token = self.share().data['token']
        Order.objects.filter(pk=self.o.pk).update(status='delivered', delivered_at=timezone.now() - timedelta(hours=4))
        self.assertEqual(APIClient().get(f'/api/orders/track/{token}/').status_code, 410)
        self.assertEqual(APIClient().get('/api/orders/track/nope/').status_code, 404)
