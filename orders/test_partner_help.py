"""Problem button and ready messages for delivery partners (sir, 18 Dec 2026, point 7)."""

from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from adminpanel.alerts import find_problems
from orders.eta import estimate
from orders.models import DeliveryOffer, DeliveryProblem, Notification, Order
from .test_batching import BatchingTests as Base


class PartnerHelpTests(Base):
    # Only the helpers are used from the base class.
    def setUp(self):
        super().setUp(); cache.clear()

    def problem(self, order, kind, dp=None, **kw):
        return self.api(dp or self.rider).post(f'/api/dp/orders/{order.pk}/problem/', {'kind': kind, **kw}, format='json')

    def alerts(self):
        return [p for k, p in find_problems().items() if k.startswith('partner_problem')]

    def test_shop_late_moves_the_time(self):
        o = self.order(self.a, 3, rider=self.rider, stage='arrived_at_shop', food_ready_at=timezone.now())
        before = estimate(o)['eta_minutes']
        self.assertEqual(self.problem(o, 'shop_late', minutes=15).status_code, 200)
        o.refresh_from_db()
        self.assertIsNone(o.food_ready_at)
        self.assertGreaterEqual(estimate(o)['eta_minutes'], before + 12)
        self.assertEqual(set(Notification.objects.filter(order=o, type='order_update').values_list('user_id', flat=True)),
                         {self.buyer.pk, self.a.user_id})
        self.problem(o, 'shop_late'); self.problem(o, 'shop_late')
        self.assertEqual(self.problem(o, 'shop_late').status_code, 409)      # at most 3 times
        self.assertEqual(self.alerts(), [])

    def test_shop_late_never_makes_the_time_earlier_and_not_after_pickup(self):
        o = self.order(self.a, 3, ready=30, rider=self.rider)
        at = o.ready_at
        self.problem(o, 'shop_late', minutes=5); o.refresh_from_db()
        self.assertEqual(o.ready_at, at)
        Order.objects.filter(pk=o.pk).update(dp_status='picked_up', status='dispatched')
        self.assertEqual(self.problem(o, 'shop_late').status_code, 409)

    def test_customer_does_not_answer(self):
        o = self.order(self.a, 3, rider=self.rider, stage='picked_up', status='dispatched')
        self.assertEqual(self.problem(o, 'customer_no_answer').status_code, 409)
        Order.objects.filter(pk=o.pk).update(dp_status='arrived_at_buyer')
        first = self.problem(o, 'customer_no_answer').data
        self.assertEqual(self.problem(o, 'customer_no_answer').data['since'], first['since'])    # the clock does not restart
        self.assertEqual(Notification.objects.filter(order=o, user=self.buyer).count(), 1)
        self.assertEqual(self.api(self.rider).get('/api/dp/orders/active/').data['customer_waiting_since'], first['since'])
        self.assertEqual(self.alerts()[0]['severity'], 'critical')
        Order.objects.filter(pk=o.pk).update(dp_status='delivered', status='delivered')
        self.assertEqual(self.alerts(), [])                                                      # closes by itself

    def test_breakdown_moves_only_food_not_picked_up(self):
        kept = self.order(self.a, 3, rider=self.rider, stage='picked_up', status='dispatched')
        moved = self.order(self.b, 3.2, rider=self.rider)
        DeliveryOffer.objects.create(order=moved, delivery_partner=self.rider.user, status='accepted', expires_at=timezone.now())
        other = self.partner(0.5)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.problem(kept, 'breakdown')
        self.assertEqual((len(r.data['moved']), len(r.data['kept'])), (1, 1))
        for o in (kept, moved):
            o.refresh_from_db()
        self.assertEqual(kept.delivery_partner_id, self.rider.user_id)
        self.assertIsNone(moved.delivery_partner_id)
        self.assertEqual(DeliveryOffer.objects.get(order=moved, status='pending').delivery_partner_id, other.user_id)
        self.rider.refresh_from_db(); self.assertFalse(self.rider.is_online)
        self.assertEqual([a['entity_id'] for a in self.alerts()], [str(kept.pk)])

    def test_old_order_is_still_offered_after_a_breakdown(self):
        from orders.dispatch_service import retry_recent_unassigned_orders
        o, plain = self.order(self.a, 3, rider=self.rider), self.order(self.a, 3)
        Order.objects.update(created_at=timezone.now() - timedelta(minutes=50))
        self.problem(o, 'breakdown')
        other = self.partner(0.5)
        self.assertEqual(retry_recent_unassigned_orders(), 1)
        self.assertEqual(DeliveryOffer.objects.get().delivery_partner_id, other.user_id)
        self.assertFalse(DeliveryOffer.objects.filter(order=plain).exists())

    def test_ready_messages(self):
        o = self.order(self.a, 3, rider=self.rider)
        send = lambda key, dp=self.rider: self.api(dp).post(f'/api/dp/orders/{o.pk}/message/', {'key': key}, format='json').status_code
        self.assertEqual(send('at_gate'), 409)          # no food yet
        self.assertEqual(send('little_late'), 200)
        Order.objects.filter(pk=o.pk).update(dp_status='picked_up', status='dispatched')
        self.assertEqual([send('five_min'), send('at_gate'), send('rude words')], [200, 200, 400])
        self.assertEqual([send('pick_call') for _ in range(4)], [200, 200, 200, 429])
        self.assertEqual(send('at_gate', self.partner(1)), 409)

    def test_only_the_partner_of_the_order(self):
        o = self.order(self.a, 3, rider=self.rider)
        self.assertEqual(self.problem(o, 'other', dp=self.partner(1)).status_code, 404)
        self.assertEqual(self.problem(o, 'nonsense').status_code, 400)
        self.assertEqual(self.problem(o, 'other', note='x' * 900).status_code, 200)
        self.assertEqual(len(DeliveryProblem.objects.get().note), 200)


# The base tests run in test_batching.py; do not run them twice.
for _name in [n for n in dir(Base) if n.startswith('test_')]:
    setattr(PartnerHelpTests, _name, None)
del Base
