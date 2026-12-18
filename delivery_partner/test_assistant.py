"""Target, levels, busy times, week, going home and SOS (sir, 18 Dec 2026, point 7)."""
from datetime import timedelta
from decimal import Decimal as D

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.alerts import scan
from adminpanel.models import Alert
from billing.models import PartnerEarning
from delivery_partner.assistant import busy, level
from delivery_partner.models import DeliveryPartner, PartnerSOS
from orders.dispatch_service import create_next_delivery_offer
from orders.models import Order
from users.models import User
from vendors.models import Vendor

KM = 1 / 111.2


class AssistantTests(TestCase):
    def setUp(self):
        cache.clear()
        self.u = User.objects.create(full_name='Ravi', phone_number='9870000001', user_type='delivery_partner', town='Kodur')
        self.dp = DeliveryPartner.objects.create(user=self.u, status='approved', is_online=True, current_latitude=14.0, current_longitude=79.0,
                                                 location_updated_at=timezone.now())
        self.buyer = User.objects.create(full_name='B', phone_number='9870000002', user_type='buyer')
        o = User.objects.create(full_name='O', phone_number='9870000003', user_type='vendor')
        self.shop = Vendor.objects.create(user=o, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur',
                                          status='approved', latitude=D('14'), longitude=D('79'))
        self.c = APIClient(); self.c.force_authenticate(self.u)

    def order(self, north=1, **kw):
        return Order.objects.create(**{**dict(buyer=self.buyer, vendor=self.shop, total_amount=D('200'), delivery_fee=D('20'), delivery_address='x',
                                              delivery_latitude=14 + north * KM, delivery_longitude=79.0, status='preparing',
                                              accepted_at=timezone.now()), **kw})

    def done(self, days_ago=0, hour=None, partner=True):
        at = timezone.localtime() - timedelta(days=days_ago)
        if hour is not None:
            at = at.replace(hour=hour, minute=0)
        o = self.order(status='delivered', dp_status='delivered', delivery_partner=self.u if partner else None)
        Order.objects.filter(pk=o.pk).update(created_at=at, delivered_at=at)
        return o, at

    def get(self):
        r = self.c.get('/api/dp/assistant/'); self.assertEqual(r.status_code, 200); return r.data

    def test_new_partner_sees_an_empty_start(self):
        d = self.get()
        self.assertEqual((d['target'], d['level']['name'], d['busy'], d['week']['best'], d['sos']), ({'done': 0, 'goal': 8}, 'bronze', None, None, False))
        self.assertEqual(len(d['week']['days']), 7)
        c = APIClient(); c.force_authenticate(self.buyer)
        self.assertEqual(c.get('/api/dp/assistant/').status_code, 403)

    def test_levels(self):
        self.assertEqual([level(n)['name'] for n in (0, 39, 40, 99, 100)], ['bronze', 'bronze', 'silver', 'silver', 'gold'])
        self.assertEqual((level(39)['left'], level(70)['left'], level(70)['progress'], level(500)['next']), (1, 30, 0.5, None))

    def test_target_and_week(self):
        for ago in (0, 0, 2, 8):
            o, at = self.done(ago)
        o, at = self.done(2)
        PartnerEarning.objects.create(order=o, partner=self.u, base_pay=D('20'), incentive=D('15'), total=D('35'), delivered_at=at)
        d = self.get()
        self.assertEqual(d['target']['done'], 2)
        self.assertEqual((d['week']['this']['deliveries'], d['week']['this']['earnings']), (4, 95.0))   # 20+20+20+35
        self.assertEqual((d['week']['last']['deliveries'], d['week']['last']['earnings']), (1, 20.0))
        self.assertEqual((d['week']['best']['earnings'], d['week']['best']['deliveries']), (55.0, 2))

    def test_busy_needs_enough_orders_and_hides_counts(self):
        for _ in range(29):
            self.done(1, hour=19, partner=False)
        self.assertIsNone(busy('Kodur'))
        cache.clear(); self.done(1, hour=9, partner=False)
        b = busy(' kodur ')
        self.assertIn(b['best_from'], (18, 19))
        self.assertEqual({h['hour']: h['level'] for h in b['hours']}, {9: 'low', 19: 'high'})
        self.assertEqual(set(b['shops'][0]), {'name', 'latitude', 'longitude'})
        self.assertIsNone(busy('Nellore'))

    def test_going_home(self):
        post = lambda **kw: self.c.post('/api/dp/going-home/', kw, format='json')
        self.assertEqual(post(on=True).status_code, 400)                       # no home saved yet
        self.assertEqual(post(latitude='abc', longitude=1).status_code, 400)
        self.assertTrue(post(latitude=14 + 5 * KM, longitude=79.0).data['saved'])
        self.assertTrue(post(on=True).data['on'])
        self.assertIsNone(create_next_delivery_offer(self.order(-2).pk))       # away from home
        self.assertIsNotNone(create_next_delivery_offer(self.order(3).pk))     # towards home
        DeliveryPartner.objects.update(going_home_until=timezone.now() - timedelta(minutes=1))
        self.assertIsNotNone(create_next_delivery_offer(self.order(-2).pk))    # it ends by itself
        post(on=True)
        self.c.post('/api/dp/duty/toggle/', {'is_online': False}, format='json')
        self.assertFalse(self.get()['home']['on'])

    def test_sos(self):
        post = lambda **kw: self.c.post('/api/dp/sos/', kw, format='json')
        self.assertTrue(post(on=True, latitude=14.1, longitude=79.1).data['sos']); post(on=True)
        self.assertEqual(PartnerSOS.objects.count(), 1)
        a = Alert.objects.get(kind='partner_sos')
        self.assertEqual((a.severity, a.status), ('critical', 'open')); self.assertIn('14.1,79.1', a.detail); self.assertIn('9870000001', a.detail)
        DeliveryPartner.objects.update(current_latitude=14.2, location_updated_at=timezone.now()); scan()
        self.assertIn('14.2,79.0', Alert.objects.get(kind='partner_sos').detail)   # the place follows the partner
        self.assertTrue(self.get()['sos'])
        post(on=False); scan()
        self.assertEqual(Alert.objects.get(kind='partner_sos').status, 'resolved')
        self.assertTrue(post(on=True, latitude='x').data['sos'])                   # no GPS: still works
