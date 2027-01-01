"""Rider assignment (founder, 1 Jan 2027): waited longest first; auto Offline after ignored offers."""
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from delivery_partner.matching import find_nearby_delivery_partners
from delivery_partner.models import DeliveryPartner
from orders.dispatch_service import auto_offline_if_ignoring, expire_delivery_offer
from orders.models import DeliveryOffer, Notification, Order
from orders import test_batching


class AssignmentTests(test_batching.BatchingTests):
    def test_same_distance_waited_longest_goes_first(self):
        DeliveryPartner.objects.filter(pk=self.rider.pk).update(is_online=False)
        busy_before = self.partner(0.1)
        rested = self.partner(0.1)
        old = timezone.now() - timedelta(hours=3)
        for dp, when in ((busy_before, timezone.now() - timedelta(minutes=5)), (rested, old)):
            o = self.order(self.a, 3, rider=dp, stage='delivered', status='delivered')
            Order.objects.filter(pk=o.pk).update(updated_at=when)
        # both delivered once today: the one idle for 3 hours is asked first
        self.a.refresh_from_db()
        first = find_nearby_delivery_partners(self.a)[0][0]
        self.assertEqual(first.pk, rested.pk)

    def _expire(self, n):
        for _ in range(n):
            o = self.order(self.a, 3)
            DeliveryOffer.objects.create(order=o, delivery_partner=self.rider.user, status='pending',
                                         expires_at=timezone.now() - timedelta(seconds=1))
            Order.objects.filter(pk=o.pk).update(dp_status='offered')
            expire_delivery_offer(DeliveryOffer.objects.get(order=o, delivery_partner=self.rider.user).pk)

    def test_off_by_default(self):
        self._expire(3)
        self.rider.refresh_from_db()
        self.assertTrue(self.rider.is_online)

    @override_settings(DP_AUTO_OFFLINE_AFTER=3)
    def test_three_ignored_in_a_row_go_offline(self):
        self._expire(2)
        self.rider.refresh_from_db()
        self.assertTrue(self.rider.is_online)
        self._expire(1)
        self.rider.refresh_from_db()
        self.assertFalse(self.rider.is_online)
        self.assertTrue(Notification.objects.filter(user=self.rider.user, title='You are Offline now').exists())
