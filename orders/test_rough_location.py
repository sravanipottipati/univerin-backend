"""Founder, 31 Dec 2026: an order pinned at the middle of a town warns the rider and admins."""
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from adminpanel.models import Town
from orders.models import Order
from orders.rough_location import WARNING, address_for_rider, is_rough
from users.models import User
from vendors.models import Vendor


@override_settings(GOOGLE_MAPS_API_KEY='')
class RoughLocationTests(TestCase):
    def setUp(self):
        cache.clear()
        Town.objects.create(name='Rajampet', latitude=14.1900, longitude=79.1600)
        b = User.objects.create(full_name='B', phone_number='9000077001', user_type='buyer')
        o = User.objects.create(full_name='O', phone_number='9000077002', user_type='vendor')
        self.v = Vendor.objects.create(user=o, shop_name='S', category='restaurant', phone_number='9', address='x', town='Rajampet', status='approved')
        self.make = lambda lat, lng: Order.objects.create(buyer=b, vendor=self.v, total_amount=100, delivery_address='Main road',
                                                          delivery_latitude=lat, delivery_longitude=lng)

    def test_town_middle_and_old_default_are_rough(self):
        self.assertTrue(is_rough(self.make(14.1901, 79.1601)))          # about 15 m from the middle
        self.assertFalse(is_rough(self.make(14.1910, 79.1600)))         # about 110 m away: not the middle
        self.assertTrue(is_rough(self.make(14.4426, 79.9865)))          # the old map default (Nellore)
        self.assertTrue(is_rough(self.make(None, None)))
        far = self.make(14.2000, 79.1700)                               # about 1.5 km away: a real house
        self.assertFalse(is_rough(far))
        self.assertEqual(address_for_rider(far), 'Main road')
        self.assertEqual(address_for_rider(self.make(14.19, 79.16)), WARNING + 'Main road')

    @override_settings(GOOGLE_MAPS_API_KEY='k')
    def test_google_town_answer_is_rough_and_lookup_failure_is_safe(self):
        class R:
            def json(self):
                return {'results': [{'geometry': {'location': {'lat': 14.1950, 'lng': 79.1650}}}]}
        with patch('requests.get', return_value=R()):
            self.assertTrue(is_rough(self.make(14.1950, 79.1650)))
        cache.clear()
        with patch('requests.get', side_effect=OSError('down')):
            self.assertFalse(is_rough(self.make(14.2000, 79.1700)))     # never stops anything

    def test_admin_alert(self):
        from adminpanel.alerts import find_problems
        o = self.make(14.19, 79.16)
        self.assertIn(f'rough_location:{o.id}', find_problems())


    def test_refuse_switch_and_confirmation(self):
        from orders.rough_location import refuse
        self.assertIsNone(refuse(14.19, 79.16))                         # switch off: nothing refused
        with self.settings(ROUGH_LOCATION_BLOCK=True):
            self.assertTrue(refuse(14.19, 79.16)['location_rough'])
            self.assertIsNone(refuse(14.19, 79.16, confirmed=True))     # "this is exactly my house"
            self.assertIsNone(refuse(14.2000, 79.1700))
            self.assertIsNone(refuse(None, None))                        # left to the normal checks
