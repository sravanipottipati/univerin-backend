from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.test_matching import NearbyDeliveryPartnerMatchingTests
from orders.dispatch_service import create_next_delivery_offer
from orders.models import DeliveryOffer, Notification, Order, OrderTransfer


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'transfer'}})
class TransferTests(TestCase):
    """Founder, 24 Dec 2026: a rider who cannot finish hands the order to another rider with a code."""
    def setUp(self):
        cache.clear()
        NearbyDeliveryPartnerMatchingTests.setUp(self)
        from django.contrib.auth import get_user_model
        self.buyer = get_user_model().objects.create_user(phone_number='9000000991', full_name='Buyer', user_type='buyer')
        self.order = Order.objects.create(buyer=self.buyer, vendor=self.vendor, status='dispatched', total_amount=300,
                                          payment_mode='cod', delivery_address='x', dp_status='picked_up')
        self.a, self.b = self.partners[0].user, self.partners[1].user
        Order.objects.filter(pk=self.order.pk).update(delivery_partner=self.a)

    def api(self, user):
        c = APIClient(); c.force_authenticate(user); return c

    def test_hand_over_with_the_code(self):
        url = f'/api/dp/orders/{self.order.pk}/transfer/'
        self.assertEqual(self.api(self.a).post(url, {}, format='json').status_code, 400)          # reason needed
        self.assertEqual(self.api(self.b).post(url, {'reason': 'vehicle'}, format='json').status_code, 404)  # not B's order
        r = self.api(self.a).post(url, {'reason': 'vehicle', 'note': 'puncture'}, format='json')
        self.assertEqual(r.status_code, 201)
        code = r.data['transfer']['code']
        self.assertEqual(len(code), 6)
        self.assertEqual(self.api(self.a).post('/api/dp/transfer/', {'code': code}, format='json').status_code, 400)  # own
        self.assertEqual(self.api(self.b).get('/api/dp/transfer/?code=000000' if code != '000000' else '/api/dp/transfer/?code=111111').status_code, 404)
        peek = self.api(self.b).get(f'/api/dp/transfer/?code={code}').data
        self.assertEqual((peek['picked_up'], peek['collect']), (True, '300.00'))
        with self.captureOnCommitCallbacks(execute=True):
            r = self.api(self.b).post('/api/dp/transfer/', {'code': code}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.order.refresh_from_db()
        self.assertEqual((self.order.delivery_partner_id, self.order.dp_status), (self.b.pk, 'picked_up'))
        t = OrderTransfer.objects.get()
        self.assertEqual((t.status, t.to_partner_id, t.reason, t.stage), ('done', self.b.pk, 'vehicle', 'picked_up'))
        self.assertTrue(Notification.objects.filter(user=self.buyer, title='New delivery partner').exists())
        self.assertEqual(self.api(self.b).post('/api/dp/transfer/', {'code': code}, format='json').status_code, 404)  # used
        self.assertEqual(self.api(self.a).get(url).data['still_mine'], False)

    def test_busy_rider_expired_code_and_cancel(self):
        url = f'/api/dp/orders/{self.order.pk}/transfer/'
        code = self.api(self.a).post(url, {'reason': 'health'}, format='json').data['transfer']['code']
        other = Order.objects.create(buyer=self.buyer, vendor=self.vendor, status='dispatched', total_amount=100,
                                     delivery_address='x', dp_status='picked_up', delivery_partner=self.b)
        self.assertEqual(self.api(self.b).post('/api/dp/transfer/', {'code': code}, format='json').status_code, 409)
        other.status = 'delivered'; other.dp_status = 'delivered'; other.save()
        OrderTransfer.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.api(self.b).post('/api/dp/transfer/', {'code': code}, format='json').status_code, 404)
        code = self.api(self.a).post(url, {'reason': 'other'}, format='json').data['transfer']['code']
        self.api(self.a).delete(url)
        self.assertEqual(self.api(self.b).post('/api/dp/transfer/', {'code': code}, format='json').status_code, 404)

    def test_guessing_is_limited(self):
        for _ in range(10):
            self.api(self.b).get('/api/dp/transfer/?code=123456')
        self.assertEqual(self.api(self.b).get('/api/dp/transfer/?code=123456').status_code, 429)

    def test_right_code_tries_do_not_count(self):
        # 31 Dec 2026: looking up and taking a right code used to count as two tries.
        from django.core.cache import cache
        cache.clear()
        for _ in range(12):
            self.api(self.b).get('/api/dp/transfer/?code=12')        # not even 6 digits: counts as wrong
        cache.clear()
        from orders.transfer import too_many_tries
        self.assertFalse(too_many_tries(self.b))


class OfferRulesTests(TestCase):
    """Founder, 24 Dec 2026: 20 seconds to accept, no declining."""
    def setUp(self):
        NearbyDeliveryPartnerMatchingTests.setUp(self)
        from django.contrib.auth import get_user_model
        buyer = get_user_model().objects.create_user(phone_number='9000000992', full_name='B', user_type='buyer')
        self.order = Order.objects.create(buyer=buyer, vendor=self.vendor, status='accepted', total_amount=250, delivery_address='x')

    def test_twenty_seconds_and_no_decline(self):
        offer = create_next_delivery_offer(self.order.id)
        self.assertAlmostEqual((offer.expires_at - offer.offered_at).total_seconds(), 20, delta=1)
        c = APIClient(); c.force_authenticate(offer.delivery_partner)
        r = c.post(f'/api/dp/orders/{self.order.id}/reject/')
        self.assertEqual(r.status_code, 409)
        offer.refresh_from_db()
        self.assertEqual(offer.status, 'pending')
        self.assertEqual(DeliveryOffer.objects.count(), 1)
