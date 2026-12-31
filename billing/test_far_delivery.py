"""Delivery up to 10 km behind DELIVERY_UP_TO_10KM (founder, 31 Dec 2026)."""
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings

from billing.config import rules_from_config
from billing.engine import NotServiceable, delivery_band
from orders.checkout_pricing import calculate_delivery_fee


def shop_at(lat=17.0, lng=78.0):
    return SimpleNamespace(latitude=lat, longitude=lng, min_order=Decimal('0'))


KM = 1 / 111.2          # about one km of latitude


class FarDeliveryTests(SimpleTestCase):
    def test_off_by_default_beyond_six_km_is_refused(self):
        rules = rules_from_config(None)
        self.assertEqual(delivery_band(Decimal('6'), rules)[1], Decimal('40.00'))
        with self.assertRaises(NotServiceable):
            delivery_band(Decimal('7'), rules)
        with self.assertRaises(ValueError):
            calculate_delivery_fee(shop_at(), 17.0 + 7 * KM, 78.0, Decimal('100'))

    @override_settings(DELIVERY_UP_TO_10KM=True)
    def test_on_six_to_ten_km(self):
        rules = rules_from_config(None)
        self.assertEqual(delivery_band(Decimal('5'), rules)[1], Decimal('40.00'))
        self.assertEqual(delivery_band(Decimal('7'), rules), (Decimal('8'), Decimal('70')))
        self.assertEqual(delivery_band(Decimal('9.5'), rules), (Decimal('10'), Decimal('90')))
        with self.assertRaises(NotServiceable):
            delivery_band(Decimal('10.5'), rules)
        self.assertEqual(calculate_delivery_fee(shop_at(), 17.0 + 7 * KM, 78.0, Decimal('100')), Decimal('70.00'))
        self.assertEqual(calculate_delivery_fee(shop_at(), 17.0 + 9 * KM, 78.0, Decimal('100')), Decimal('90.00'))
        with self.assertRaises(ValueError):
            calculate_delivery_fee(shop_at(), 17.0 + 11 * KM, 78.0, Decimal('100'))

    @override_settings(DELIVERY_UP_TO_10KM=True)
    def test_bands_added_only_once(self):
        rules = rules_from_config(None)
        self.assertEqual([b[0] for b in rules.delivery_bands], [Decimal('2.00'), Decimal('4.00'), Decimal('6.00'), Decimal('8'), Decimal('10')])


from django.test import TestCase
from rest_framework.test import APIClient


class FarShopsSeenTests(TestCase):
    def setUp(self):
        from users.models import User
        from vendors.models import Vendor
        u = User.objects.create(full_name='O', phone_number='9100070001', user_type='vendor')
        Vendor.objects.create(user=u, shop_name='Far Biryani', category='restaurant', phone_number='9', address='x',
                              town='Rajampet', status='approved', latitude=14.19 + 8 * KM, longitude=79.16,
                              is_open=True, is_visible=True, delivery_radius=5.0)

    def names(self):
        r = APIClient().get('/api/vendors/nearby/?lat=14.19&lng=79.16&radius=20')
        rows = r.data if isinstance(r.data, list) else r.data.get('results', r.data.get('shops', []))
        return [x['shop_name'] for x in rows]

    def test_off_shop_eight_km_away_not_seen(self):
        self.assertNotIn('Far Biryani', self.names())

    @override_settings(DELIVERY_UP_TO_10KM=True)
    def test_on_shop_eight_km_away_seen(self):
        self.assertIn('Far Biryani', self.names())
