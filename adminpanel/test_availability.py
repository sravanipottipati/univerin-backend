from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from delivery_partner.availability import close_silent_sessions, save_preferences, today_summary
from delivery_partner.models import DeliveryPartner, OnlineSession
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .test_dashboard import API, signed_in


class SessionTests(TestCase):
    def setUp(self):
        self.u = User.objects.create(full_name='Ravi', phone_number='9920000001', user_type='delivery_partner', town='Kodur')
        self.dp = DeliveryPartner.objects.create(user=self.u, status='approved')

    def test_online_offline_records_sessions(self):
        self.assertEqual(OnlineSession.objects.count(), 0)
        self.dp.is_online = True
        self.dp.save(update_fields=['is_online', 'updated_at'])
        s = OnlineSession.objects.get()
        self.assertIsNone(s.ended_at)
        self.assertEqual(s.town, 'Kodur')
        dp = DeliveryPartner.objects.get(pk=self.dp.pk)   # fresh load, like a request
        dp.save()                                          # no change → no new session
        self.assertEqual(OnlineSession.objects.count(), 1)
        dp.is_online = False
        dp.save(update_fields=['is_online', 'updated_at'])
        s.refresh_from_db()
        self.assertEqual(s.ended_by, 'partner')
        self.assertIsNotNone(s.ended_at)

    def test_toggle_api_and_offline_during_delivery(self):
        from rest_framework.test import APIClient
        c = APIClient(); c.force_authenticate(self.u)
        self.assertTrue(c.post('/api/dp/duty/toggle/', {'is_online': True}, format='json').data['is_online'])
        owner = User.objects.create(full_name='O', phone_number='9920000002', user_type='vendor')
        buyer = User.objects.create(full_name='B', phone_number='9920000003', user_type='buyer')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur')
        Order.objects.create(buyer=buyer, vendor=shop, total_amount=Decimal('100'), delivery_address='x', payment_mode='cod',
                             status='preparing', dp_status='picked_up', delivery_partner=self.u)
        r = c.post('/api/dp/duty/toggle/', {'is_online': False}, format='json')
        self.assertFalse(r.data['is_online'])
        self.assertEqual(r.data['active_deliveries'], 1)
        self.assertIn('finish', r.data['notice'])
        self.assertEqual(today_summary(DeliveryPartner.objects.get(pk=self.dp.pk))['active_deliveries'], 1)

    def test_silent_partner_set_offline_but_not_mid_delivery(self):
        self.dp.is_online = True
        self.dp.save()
        DeliveryPartner.objects.filter(pk=self.dp.pk).update(location_updated_at=timezone.now() - timedelta(minutes=45))
        with override_settings(DP_NO_SIGNAL_MINUTES=0):           # founder, 2 Jan 2027: stay Online
            self.assertEqual(close_silent_sessions(), 0)
            self.assertTrue(DeliveryPartner.objects.get(pk=self.dp.pk).is_online)
        self.assertEqual(close_silent_sessions(), 1)
        self.assertEqual(OnlineSession.objects.get().ended_by, 'no_signal')
        self.assertFalse(DeliveryPartner.objects.get(pk=self.dp.pk).is_online)

    def test_preferences(self):
        self.assertIsNone(save_preferences(self.dp, {'days': [0, 1, 2], 'start_time': '10:00', 'end_time': '22:00'}))
        self.assertEqual(save_preferences(self.dp, {'start_time': '10:00'}), 'Give both a start and an end time.')
        self.assertIsNotNone(save_preferences(self.dp, {'days': [9]}))


@override_settings(DEBUG=False)
class AvailabilityDashboardTests(TestCase):
    def test_dashboard_counts(self):
        for i, (town, online) in enumerate([('Kodur', True), ('Kodur', False), ('Rajampet', True)]):
            u = User.objects.create(full_name=f'P{i}', phone_number=f'99210000{i:02d}', user_type='delivery_partner', town=town)
            dp = DeliveryPartner.objects.create(user=u, status='approved', location_updated_at=timezone.now())
            dp.is_online = online
            dp.save()
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'partner-availability/').data
        self.assertEqual(d['summary']['registered'], 3)
        self.assertEqual(d['summary']['online'], 2)
        kodur = next(t for t in d['towns'] if t['town'] == 'Kodur')
        self.assertEqual((kodur['registered'], kodur['online'], kodur['available']), (2, 1, 1))
        self.assertEqual(len(d['hours']), 24)
        town_admin = signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        self.assertEqual([t['town'] for t in town_admin.get(API + 'partner-availability/').data['towns']], ['Rajampet'])
