from django.test import TestCase, override_settings

from users.models import User
from vendors.models import Vendor

from .models import AuditLog, Town
from .test_dashboard import API, signed_in
from .towns import canonical_town


class CanonicalTownTests(TestCase):
    def setUp(self):
        for n in ('Rajampet', 'Kodur', 'Rayachoti', 'Kadapa'):
            Town.objects.create(name=n)

    def test_spellings(self):
        self.assertEqual(canonical_town('rajampet '), 'Rajampet')
        self.assertEqual(canonical_town('Rajampeta'), 'Rajampet')
        self.assertEqual(canonical_town('Raja mpet'), 'Rajampet')
        self.assertEqual(canonical_town('Rayachoty'), 'Rayachoti')
        self.assertEqual(canonical_town('Kadappa'), 'Kadapa')
        self.assertEqual(canonical_town('Tirupati'), 'Tirupati')  # unknown: kept
        self.assertEqual(canonical_town('Kodur'), 'Kodur')

    def test_saved_on_vendor_and_user(self):
        u = User.objects.create(full_name='O', phone_number='9970000001', user_type='vendor', town='rayachoty')
        self.assertEqual(User.objects.get(pk=u.pk).town, 'Rayachoti')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='RAJAMPETA')
        self.assertEqual(Vendor.objects.get(pk=v.pk).town, 'Rajampet')


@override_settings(DEBUG=False)
class RestaurantTownTests(TestCase):
    def test_admin_sets_town(self):
        Town.objects.create(name='Kodur')
        u = User.objects.create(full_name='O', phone_number='9970000002', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='S', category='restaurant', phone_number='9', address='x', town='Somewhere')
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(c.get(API + f'restaurants/{v.id}/').data['town_choices'], ['Kodur'])
        csrf = c.get(API + 'auth/me/').data['csrf']
        r = c.post(API + f'restaurants/{v.id}/town/', {'town': 'kodur'}, format='json', HTTP_X_ADMIN_CSRF=csrf)
        self.assertEqual(r.status_code, 200)
        v.refresh_from_db()
        self.assertEqual(v.town, 'Kodur')
        self.assertTrue(AuditLog.objects.filter(action='restaurant_town_set').exists())
