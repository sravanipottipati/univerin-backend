from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from orders import test_delivery_otp
from orders.management.commands.run_push_notification_worker import process_job
from orders.models import Order, PushNotificationJob
from orders.pickup import pickup_code, pickup_json


class PickupTests(TestCase):
    def setUp(self):
        cache.clear()
        test_delivery_otp.DeliveryOTPTests.setUp(self)
        Order.objects.filter(pk=self.order.pk).update(dp_status='arrived_at_shop', status='preparing', delivery_otp=None)
        self.other = Order.objects.create(order_number='UNI-OTP-002', buyer=self.buyer, vendor=self.order.vendor,
                                          status='preparing', total_amount=1, delivery_address='x')
        # These tests are for a restaurant that asks for the code (31 Dec 2026: each restaurant chooses).
        type(self.order.vendor).objects.filter(pk=self.order.vendor_id).update(pickup_code_required=True)

    def client_for(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def pick(self, **body):
        with patch('orders.dp_views.create_notification'):
            r = self.client_for(self.dp).post(f'/api/dp/orders/{self.order.id}/status/', {'dp_status': 'picked_up', **body}, format='json')
        self.order.refresh_from_db()
        return r

    def test_wrong_packet_is_refused_and_the_right_one_works(self):
        r = self.pick(pickup_code=pickup_json(self.other)['pickup_qr'])
        self.assertEqual((r.status_code, r.data['pickup_error'], r.data['packet']), (400, 'wrong_order', '002'))
        wrong = f'{(int(pickup_code(self.order)) + 1) % 10000:04d}'
        self.assertEqual(self.pick(pickup_code=wrong).data['pickup_error'], 'wrong_code')
        self.assertEqual(self.pick(pickup_code='').status_code, 400)
        self.assertEqual(self.order.dp_status, 'arrived_at_shop')
        self.assertEqual(self.pick(pickup_code=pickup_json(self.order)['pickup_qr']).status_code, 200)
        self.assertEqual((self.order.dp_status, self.order.pickup_check), ('picked_up', 'scan'))

    def test_typed_code_no_code_and_older_apps(self):
        type(self.order.vendor).objects.filter(pk=self.order.vendor_id).update(pickup_code_required=False)   # a no-code shop
        for body, saved in (({'pickup_code': pickup_code(self.order)}, 'code'), ({'no_pickup_code': True}, 'none'), ({}, '')):
            Order.objects.filter(pk=self.order.pk).update(dp_status='arrived_at_shop', pickup_check='')
            self.assertEqual(self.pick(**body).status_code, 200)
            self.assertEqual(self.order.pickup_check, saved)

    def test_code_required_switch_blocks_every_skip(self):
        # Founder, 31 Dec 2026: with PICKUP_CODE_REQUIRED only the right code or QR picks up.
        with self.settings(PICKUP_CODE_REQUIRED=True):
            for body in ({'no_pickup_code': True}, {}, {'pickup_code': 'hello'}, {'pickup_code': 'https://example.com/photo'}):
                r = self.pick(**body)
                self.assertEqual(r.status_code, 400, body)
                self.assertEqual(self.order.dp_status, 'arrived_at_shop')
            self.assertEqual(self.pick(no_pickup_code=True).data['pickup_error'], 'code_needed')
            self.assertEqual(self.pick(pickup_code=pickup_code(self.order)).status_code, 200)
            self.assertEqual((self.order.dp_status, self.order.pickup_check), ('picked_up', 'code'))

    def test_default_shop_needs_no_code(self):
        # Founder, 31 Dec 2026: by default no code; anything typed works, the wrong packet's QR does not.
        type(self.order.vendor).objects.filter(pk=self.order.vendor_id).update(pickup_code_required=False)
        r = self.pick(pickup_code=pickup_json(self.other)['pickup_qr'])
        self.assertEqual((r.status_code, r.data['pickup_error']), (400, 'wrong_order'))
        self.assertEqual(self.pick(pickup_code='0000').status_code, 200)
        self.assertEqual((self.order.dp_status, self.order.pickup_check), ('picked_up', 'none'))
        Order.objects.filter(pk=self.order.pk).update(dp_status='arrived_at_shop', pickup_check='')
        self.assertEqual(self.pick(no_pickup_code=True).status_code, 200)

    def test_guessing_is_stopped(self):
        wrong = f'{(int(pickup_code(self.order)) + 1) % 10000:04d}'
        for _ in range(10):
            self.pick(pickup_code=wrong)
        self.assertEqual(self.pick(pickup_code=pickup_code(self.order)).data['pickup_error'], 'too_many')

    def test_only_the_shop_sees_the_code(self):
        shop = self.client_for(self.order.vendor.user)
        url = f'/api/orders/{self.order.id}/'
        self.assertEqual(shop.get(url).data['pickup_code'], pickup_code(self.order))
        rows = shop.get('/api/orders/vendor/').data['orders']
        self.assertTrue(all(r['pickup_qr'].endswith(r['pickup_code']) for r in rows))
        self.assertNotIn('pickup_code', self.client_for(self.buyer).get(url).data)
        self.assertNotIn('pickup_code', self.client_for(self.dp).get('/api/dp/orders/active/').data)

    def test_order_sound_only_on_phones_that_have_it(self):
        seller = self.order.vendor.user
        for has, kind, channel in ((False, 'new_order', 'default'), (True, 'new_order', 'new-orders'), (True, 'refund', 'default')):
            body = {'push_token': 'ExponentPushToken[x]', **({'order_sound': True} if has else {})}
            self.assertEqual(self.client_for(seller).post('/api/users/save-push-token/', body, format='json').status_code, 200)
            job = PushNotificationJob.objects.create(user=seller, push_token='ExponentPushToken[x]', title='t', message='m',
                                                     payload={'type': kind}, status='processing', attempts=1)
            with patch('orders.management.commands.run_push_notification_worker.requests.post') as post:
                post.return_value.json.return_value = {'data': {'status': 'ok', 'id': 'x'}}
                process_job(job.pk)
            self.assertEqual(post.call_args.kwargs['json']['channelId'], channel)
