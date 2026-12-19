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


@override_settings(DEBUG=False)
class TownAreaTests(TestCase):
    """Utukuru is a village near Rajampet: it must count as Rajampet."""
    CENTRE = (14.1954, 79.1585)

    def setUp(self):
        self.town = Town.objects.create(name='Rajampet')
        self.kodur = Town.objects.create(name='Kodur', latitude=13.9500, longitude=79.3500, radius_km=10)
        self.c = signed_in('super_admin', scope_all=True)
        self.c.credentials(HTTP_X_ADMIN_CSRF=self.c.get(API + 'auth/me/').data['csrf'])

    def shop(self, phone, town, lat=None, lng=None):
        u = User.objects.create(full_name='O', phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=u, shop_name=f'Shop {phone}', category='restaurant', phone_number='9', address='x', town=town,
                                     latitude=lat, longitude=lng, status='approved')

    def area(self, **kw):
        return self.c.post(f'{API}towns/{self.town.id}/area/', {'centre': '14.1954, 79.1585', 'radius_km': 10, 'villages': [], **kw}, format='json')

    def test_old_and_new_shops_in_the_village(self):
        near, far = self.shop('9970000011', 'Utukuru', 14.2300, 79.1800), self.shop('9970000012', 'Nandalur', 14.5000, 79.1000)
        fixed = self.shop('9970000013', 'Kodur', 14.2000, 79.1600)          # an admin chose a town: it stays
        self.assertEqual(near.town, 'Utukuru')
        r = self.area(preview=True)
        self.assertEqual([x['town'] for x in r.data['restaurants']], ['Utukuru'])
        near.refresh_from_db()
        self.assertEqual(near.town, 'Utukuru')                              # preview changes nothing
        self.assertEqual(self.area().status_code, 200)
        for v, want in ((near, 'Rajampet'), (far, 'Nandalur'), (fixed, 'Kodur')):
            v.refresh_from_db()
            self.assertEqual(v.town, want)
        self.assertEqual(self.shop('9970000014', 'Utukuru', 14.2300, 79.1800).town, 'Rajampet')
        self.assertEqual(self.shop('9970000015', 'Someplace', 13.9600, 79.3600).town, 'Kodur')
        self.assertTrue(AuditLog.objects.filter(action='town_area_set').exists())

    def test_village_names_without_a_location(self):
        u = User.objects.create(full_name='B', phone_number='9970000021', user_type='buyer', town='Utukuru')
        self.assertEqual(self.area(villages=['Utukuru', ' utukuru ', 'x']).status_code, 200)
        u.refresh_from_db()
        self.assertEqual(u.town, 'Rajampet')
        self.assertEqual(canonical_town('UTUKURU'), 'Rajampet')
        self.assertEqual(self.area(villages=['Kodur']).status_code, 400)

    def test_checks_and_public_list(self):
        for bad in ({'centre': 'Rajampet'}, {'centre': '1, 2'}, {'radius_km': 0}, {'radius_km': 80}, {'radius_km': 'x'}):
            self.assertEqual(self.area(**bad).status_code, 400, bad)
        self.assertEqual(self.area(radius_km=30).data['meets'], ['Kodur'])
        from rest_framework.test import APIClient
        d = APIClient().get('/api/towns/').data
        self.assertEqual(d['towns'], ['Kodur', 'Rajampet'])
        self.assertIn({'name': 'Rajampet', 'lat': 14.1954, 'lng': 79.1585, 'km': 30.0}, d['areas'])
        self.shop('9970000031', 'Rajampet', 14.2, 79.2)
        self.assertEqual(self.c.get(f'{API}towns/{self.town.id}/area/').data['suggested'], '14.2, 79.2')
        staff = signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        h = {'HTTP_X_ADMIN_CSRF': staff.get(API + 'auth/me/').data['csrf']}
        self.assertEqual(staff.post(f'{API}towns/{self.town.id}/area/', {}, format='json', **h).status_code, 403)
