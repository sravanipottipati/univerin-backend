"""One partner carrying up to three orders (sir, 18 Dec 2026, points 5 and 6)."""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from orders import batching
from orders.dispatch_service import create_next_delivery_offer, expire_delivery_offer
from orders.eta import estimate
from orders.models import DeliveryOffer, Notification, Order
from users.models import User
from vendors.models import Vendor

KM = 1 / 111.2      # about one km of latitude
ON = override_settings(MULTI_DELIVERY_ENABLED=True)


class BatchingTests(TestCase):
    def setUp(self):
        self.n = 0
        self.buyer = self.user('buyer')
        self.a, self.b = self.shop(0), self.shop(0.3)      # two shops 300 m apart, customers are to the north
        self.rider = self.partner(-0.5)

    def user(self, kind):
        self.n += 1
        return User.objects.create(full_name=f'{kind}{self.n}', phone_number=f'98{self.n:08d}', user_type=kind)

    def shop(self, north, east=0):
        o = self.user('vendor')
        return Vendor.objects.create(user=o, shop_name=f'Shop{self.n}', category='restaurant', phone_number='9', address='x', town='Kodur',
                                     status='approved', latitude=D(str(round(14 + north * KM, 6))), longitude=D(str(round(79 + east * KM, 6))))

    def partner(self, north, **kw):
        u = self.user('delivery_partner')
        return DeliveryPartner.objects.create(**{**dict(
            user=u, status='approved', is_online=True, carries_many=True, current_latitude=14 + north * KM,
            current_longitude=79.0, location_updated_at=timezone.now()), **kw})

    def order(self, shop, north, east=0, ready=0, rider=None, stage='accepted', waited=0, **kw):
        now = timezone.now()
        o = Order.objects.create(**{**dict(
            buyer=self.buyer, vendor=shop, total_amount=D('200'), subtotal=D('180'), delivery_fee=D('20'), delivery_address='home',
            delivery_latitude=14 + north * KM, delivery_longitude=79 + east * KM, status='preparing', prep_minutes=ready,
            accepted_at=now - timedelta(minutes=waited), ready_at=now + timedelta(minutes=ready),
            delivery_partner=rider.user if rider else None, dp_status=stage if rider else 'unassigned'), **kw})
        return o

    def api(self, dp):
        c = APIClient(); c.force_authenticate(dp.user); return c

    def offer(self, order):
        return create_next_delivery_offer(order.pk)

    # ── the switch ────────────────────────────────────────────────────────
    def test_off_means_one_order_as_today(self):
        self.order(self.a, 3, rider=self.rider)
        new = self.order(self.b, 3.2)
        self.assertIsNone(self.offer(new))
        DeliveryOffer.objects.create(order=new, delivery_partner=self.rider.user, expires_at=timezone.now() + timedelta(minutes=1))
        Order.objects.filter(pk=new.pk).update(dp_status='offered')
        r = self.api(self.rider).post(f'/api/dp/orders/{new.pk}/accept/')
        self.assertEqual(r.status_code, 409)
        self.assertIn('Complete your current delivery', r.data['error'])

    def test_test_phones_only(self):
        self.order(self.a, 3, rider=self.rider)
        with override_settings(MULTI_DELIVERY_TEST_PHONES=('9999999999',)):
            self.assertIsNone(self.offer(self.order(self.b, 3.2)))
        with override_settings(MULTI_DELIVERY_TEST_PHONES=(self.rider.user.phone_number,)):
            self.assertEqual(self.offer(self.order(self.b, 3.2)).kind, 'same_route')

    @ON
    def test_old_app_is_never_asked(self):
        DeliveryPartner.objects.filter(pk=self.rider.pk).update(carries_many=False)
        self.order(self.a, 3, rider=self.rider)
        self.assertIsNone(self.offer(self.order(self.b, 3.2, waited=9)))

    def test_app_says_it_can_show_many(self):
        body = {'latitude': 14.0, 'longitude': 79.0}
        for extra, want in (({}, False), ({'many_orders': True}, True), ({'many_orders': 'yes'}, False)):
            self.api(self.rider).post('/api/dp/location/update/', {**body, **extra}, format='json')
            self.rider.refresh_from_db(); self.assertIs(self.rider.carries_many, want)

    # ── point 5: same route ───────────────────────────────────────────────
    @ON
    @override_settings(MULTI_DELIVERY_SAME_ROUTE_FIRST=True)
    def test_same_route_is_offered_first_and_accepted(self):
        first = self.order(self.a, 3, rider=self.rider)
        free = self.partner(0.3)                                     # free, and nearer to the shop
        new = self.order(self.b, 3.2, ready=2)
        offer = self.offer(new)
        self.assertEqual((offer.delivery_partner_id, offer.kind), (self.rider.user_id, 'same_route'))
        self.assertLessEqual(offer.extra_km, 2)
        self.assertGreater((offer.expires_at - timezone.now()).total_seconds(), 45)
        self.assertIn('km more', Notification.objects.get(order=new).message)
        row = self.api(self.rider).get('/api/dp/orders/available/').data[0]
        self.assertEqual((row['offer_kind'], row['extra_km']), ('same_route', str(offer.extra_km)))
        self.assertEqual(self.api(self.rider).post(f'/api/dp/orders/{new.pk}/accept/').status_code, 200)
        d = self.api(self.rider).get('/api/dp/orders/active/?all=1').data
        self.assertEqual([(s['kind'], s['order_id']) for s in d['stops']],
                         [('pickup', str(first.pk)), ('pickup', str(new.pk)), ('drop', str(first.pk)), ('drop', str(new.pk))])
        self.assertEqual(len(d['orders']), 2)
        # An app that shows one order still gets one, the next stop.
        self.assertEqual(self.api(self.rider).get('/api/dp/orders/active/').data['id'], str(first.pk))
        self.assertTrue(free)

    @ON
    def test_small_order_goes_to_the_partner_on_the_same_route_first(self):
        """Founder, 28 Dec 2026: orders under Rs 350 are batch orders."""
        self.order(self.a, 3, rider=self.rider)
        self.partner(0.3)                                            # a free partner nearer to the shop
        offer = self.offer(self.order(self.b, 3.2, ready=2, subtotal=D('300')))
        self.assertEqual((offer.delivery_partner_id, offer.kind), (self.rider.user_id, 'same_route'))

    @ON
    @override_settings(MULTI_DELIVERY_SMALL_ORDER_BELOW=D('0'))
    def test_free_partner_first_then_the_one_on_the_way(self):
        """Sir's rule, 18 Dec 2026, for orders that are not small batch orders."""
        self.order(self.a, 3, rider=self.rider)
        free, new = self.partner(0.3), self.order(self.b, 3.2)
        first = self.offer(new)
        self.assertEqual((first.delivery_partner_id, first.kind), (free.user_id, 'normal'))
        with self.captureOnCommitCallbacks(execute=True), self.settings(DP_OFFER_REJECT_ENABLED=True):
            self.assertEqual(self.api(free).post(f'/api/dp/orders/{new.pk}/reject/').status_code, 200)
        second = DeliveryOffer.objects.get(order=new, status='pending')
        self.assertEqual((second.delivery_partner_id, second.kind), (self.rider.user_id, 'same_route'))

    @ON
    @override_settings(MULTI_DELIVERY_SMALL_ORDER_BELOW=D('0'))
    def test_the_one_on_the_way_is_asked_when_the_free_partner_is_silent(self):
        self.order(self.a, 3, rider=self.rider)
        free, new = self.partner(0.3), self.order(self.b, 3.2)
        first = self.offer(new)
        self.assertEqual(first.delivery_partner_id, free.user_id)
        DeliveryOffer.objects.filter(pk=first.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        expire_delivery_offer(first.pk)
        self.assertEqual(DeliveryOffer.objects.get(order=new, status='pending').delivery_partner_id, self.rider.user_id)

    @ON
    def test_not_offered_when_other_way_not_ready_or_too_late(self):
        self.order(self.a, 3, rider=self.rider)
        self.assertIsNone(self.offer(self.order(self.b, -4)))             # customer is the other way
        self.assertIsNone(self.offer(self.order(self.b, 3.2, ready=25)))  # food not ready for long
        far = self.shop(0, east=4.5)
        self.assertIsNone(self.offer(self.order(far, 3)))

    @ON
    def test_food_on_the_bike_is_protected(self):
        """Already riding to a customer 1 km away: going back for another order must not delay them over 10 minutes."""
        first = self.order(self.a, 3, rider=self.rider, stage='picked_up', status='dispatched')
        DeliveryPartner.objects.filter(pk=self.rider.pk).update(current_latitude=14 + 2 * KM)
        new = self.order(self.shop(-2.5), 3, waited=9)
        offer = self.offer(new)
        self.rider.refresh_from_db()
        self.assertEqual((offer.kind, offer.extra_minutes), ('any_route', 0))   # only after the first customer
        self.api(self.rider).post(f'/api/dp/orders/{new.pk}/accept/')
        _, plan = batching.plan_for(User.objects.get(pk=self.rider.user_id))
        self.assertEqual(plan.stops[0]['job'].id, first.pk)

    @ON
    def test_never_more_than_three(self):
        for i in range(3):
            self.order(self.a, 3 + i / 10, rider=self.rider)
        new = self.order(self.a, 3.1, waited=9)
        self.assertIsNone(self.offer(new))
        DeliveryOffer.objects.create(order=new, delivery_partner=self.rider.user, kind='any_route', expires_at=timezone.now() + timedelta(minutes=1))
        Order.objects.filter(pk=new.pk).update(dp_status='offered')
        r = self.api(self.rider).post(f'/api/dp/orders/{new.pk}/accept/')
        self.assertEqual(r.status_code, 409); self.assertIn('already have 3', r.data['error'])

    @ON
    def test_one_question_at_a_time_and_never_again_while_riding(self):
        self.order(self.a, 3, rider=self.rider)
        x, y = self.order(self.b, 3.2), self.order(self.b, 3.1)
        offer = self.offer(x)
        self.assertIsNone(self.offer(y))                               # still answering the first one
        DeliveryOffer.objects.filter(pk=offer.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        expire_delivery_offer(offer.pk)
        self.assertEqual(DeliveryOffer.objects.filter(order=x).count(), 1)   # missed once: not asked again
        self.assertIsNotNone(self.offer(y))

    # ── point 6: nobody takes it ──────────────────────────────────────────
    @ON
    def test_other_route_only_after_three_minutes(self):
        self.order(self.a, 3, rider=self.rider)
        new = self.order(self.b, -4)
        self.assertIsNone(self.offer(new))
        Order.objects.filter(pk=new.pk).update(accepted_at=timezone.now() - timedelta(minutes=4))
        offer = self.offer(new)
        self.assertEqual(offer.kind, 'any_route'); self.assertGreater(offer.extra_km, 4)
        self.assertEqual(self.api(self.rider).post(f'/api/dp/orders/{new.pk}/accept/').status_code, 200)

    @ON
    def test_free_partner_before_other_route(self):
        self.order(self.a, 3, rider=self.rider)
        free = self.partner(1)
        self.assertEqual(self.offer(self.order(self.b, -4, waited=9)).delivery_partner_id, free.user_id)

    @ON
    def test_two_normal_offers_second_must_be_on_the_way(self):
        x, y, z = self.order(self.a, 3), self.order(self.b, -4), self.order(self.b, 3.1)
        for o in (x, y, z):
            self.assertEqual(self.offer(o).kind, 'normal')
        c = self.api(self.rider)
        self.assertEqual(c.post(f'/api/dp/orders/{x.pk}/accept/').status_code, 200)
        r = c.post(f'/api/dp/orders/{y.pk}/accept/')
        self.assertEqual(r.status_code, 409); self.assertIn('not on your way', r.data['error'])
        self.assertEqual(c.post(f'/api/dp/orders/{z.pk}/accept/').status_code, 200)

    # ── the plan and the customer's time ──────────────────────────────────
    @ON
    def test_partner_at_the_shop_finishes_there(self):
        first = self.order(self.a, 3, rider=self.rider, stage='arrived_at_shop', ready=6)
        self.order(self.b, 3.2, rider=self.rider)
        s = self.api(self.rider).get('/api/dp/orders/active/?all=1').data['stops'][0]
        self.assertEqual((s['order_id'], s['here'], s['km']), (str(first.pk), True, 0))

    @ON
    def test_same_shop_and_same_customer_are_one_place(self):
        self.order(self.a, 3, rider=self.rider); self.order(self.a, 3, rider=self.rider)
        d = self.api(self.rider).get('/api/dp/orders/active/?all=1').data
        self.assertEqual([s['same_place'] for s in d['stops']], [False, True, False, True])
        self.assertAlmostEqual(d['total_km'], 3.5, delta=0.1)

    def test_customer_eta_counts_the_other_delivery(self):
        near = self.order(self.a, 2, rider=self.rider, stage='picked_up', status='dispatched')
        far = self.order(self.a, 4, rider=self.rider, stage='picked_up', status='dispatched')
        self.assertEqual(estimate(far)['stops_before'], 0)
        alone = estimate(far)['eta_minutes']
        with ON:
            self.assertEqual(estimate(near)['stops_before'], 0)
            e = estimate(Order.objects.get(pk=far.pk))
            self.assertEqual(e['stops_before'], 1); self.assertGreater(e['eta_minutes'], alone)

    @ON
    def test_missing_map_points_do_not_break(self):
        self.order(self.a, 3, rider=self.rider, delivery_latitude=None, delivery_longitude=None)
        self.assertEqual(self.api(self.rider).get('/api/dp/orders/active/?all=1').status_code, 200)
        self.assertIsNone(self.offer(self.order(self.b, 3, delivery_latitude=None, delivery_longitude=None, waited=9)))

    def test_single_order_api_is_the_same_with_the_switch_off(self):
        o = self.order(self.a, 3, rider=self.rider)
        c = self.api(self.rider)
        self.assertEqual(c.get('/api/dp/orders/active/').data['id'], str(o.pk))
        self.assertEqual(len(c.get('/api/dp/orders/active/?all=1').data['stops']), 2)
        Order.objects.filter(pk=o.pk).update(status='cancelled')
        self.assertIsNone(c.get('/api/dp/orders/active/?all=1').data)

    @ON
    @patch('orders.dp_views.create_notification')
    def test_whole_ride_with_two_orders(self, _n):
        x, y = self.order(self.a, 3, rider=self.rider), self.order(self.b, 3.2, rider=self.rider)
        c, done = self.api(self.rider), []
        step = {'accepted': 'arrived_at_shop', 'arrived_at_shop': 'picked_up', 'picked_up': 'arrived_at_buyer'}
        for _ in range(12):
            d = c.get('/api/dp/orders/active/?all=1').data
            if not d:
                break
            o = next(i for i in d['orders'] if i['id'] == d['stops'][0]['order_id'])
            if o['dp_status'] == 'arrived_at_buyer':
                otp = Order.objects.get(pk=o['id']).delivery_otp
                r = c.post(f"/api/dp/orders/{o['id']}/verify-delivery-otp/", {'otp': otp}, format='json'); done.append(o['id'])
            else:
                r = c.post(f"/api/dp/orders/{o['id']}/status/", {'dp_status': step[o['dp_status']], 'no_pickup_code': True}, format='json')
            self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(done, [str(x.pk), str(y.pk)])
