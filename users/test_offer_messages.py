from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import Notification, Order, PushNotificationJob
from orders.views import create_notification
from vendors.models import Vendor

from .models import OfferMessageChoice, User

URL = '/api/users/offer-messages/'


class OfferMessageTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000801', user_type='buyer', fcm_token='ExponentPushToken[abc]')
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def pushes(self, kind):
        before = PushNotificationJob.objects.count()
        create_notification(self.buyer, kind, 'T', 'M')
        return PushNotificationJob.objects.count() - before

    def test_offers_reach_the_phone_only_after_yes(self):
        self.assertEqual((self.pushes('coupon'), self.pushes('reward'), self.pushes('refund')), (0, 0, 1))
        self.assertEqual(Notification.objects.filter(user=self.buyer).count(), 3)          # all are in the app's list
        self.assertEqual(self.c.post(URL, {'yes': True, 'place': 'profile'}, format='json').data['choice'], True)
        self.assertEqual((self.pushes('coupon'), self.pushes('reward')), (1, 1))
        self.c.post(URL, {'yes': False, 'place': 'profile'}, format='json')
        self.assertEqual((self.pushes('coupon'), self.pushes('order_update')), (0, 1))

    def test_asked_once_after_the_first_delivered_order(self):
        self.assertEqual(self.c.get(URL).data, {'choice': None, 'ask': False})
        owner = User.objects.create(full_name='V', phone_number='9000000802', user_type='vendor')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Rajampet')
        Order.objects.create(buyer=self.buyer, vendor=shop, total_amount=100, delivery_address='x', status='delivered')
        self.assertTrue(self.c.get(URL).data['ask'])
        self.c.post(URL, {'yes': False, 'place': 'ask'}, format='json')
        self.assertEqual(self.c.get(URL).data, {'choice': False, 'ask': False})

    def test_every_change_is_kept_and_bad_requests_fail(self):
        for yes in (True, True, False):
            self.c.post(URL, {'yes': yes, 'place': 'profile'}, format='json')
        self.assertEqual(list(OfferMessageChoice.objects.values_list('yes', flat=True)), [False, True])
        for bad in ({}, {'yes': 'true', 'place': 'profile'}, {'yes': True, 'place': 'x'}):
            self.assertEqual(self.c.post(URL, bad, format='json').status_code, 400)
        self.assertEqual(APIClient().get(URL).status_code, 401)
