from decimal import Decimal

from django.test import TestCase, override_settings

from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AdminAccount, Region, Town
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class GeographyTests(TestCase):
    def setUp(self):
        self.south = Region.objects.create(name='Nellore Region')
        self.north = Region.objects.create(name='Ongole Region')
        Town.objects.create(name='Nellore', region=self.south)
        Town.objects.create(name='Kavali', region=self.south)
        Town.objects.create(name='Ongole', region=self.north)
        buyer = User.objects.create(full_name='B', phone_number='9600000001', user_type='buyer')
        for i, town in enumerate(['Nellore', 'Kavali', 'Ongole', 'Gudur']):
            u = User.objects.create(full_name='O', phone_number=f'960000010{i}', user_type='vendor')
            v = Vendor.objects.create(user=u, shop_name=f'Shop {town}', category='restaurant', phone_number='9',
                                      address='x', town=town)
            Order.objects.create(buyer=buyer, vendor=v, total_amount=Decimal('100'), status='delivered',
                                 delivery_address='x', payment_mode='cod')

    def test_super_admin_sees_all_with_performance_and_unlisted(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'geography/').data
        self.assertEqual(len(d['towns']), 3)
        nellore = [t for t in d['towns'] if t['name'] == 'Nellore'][0]
        self.assertEqual((nellore['restaurants'], nellore['orders'], nellore['sales']), (1, 1, '100.00'))
        self.assertEqual(d['unlisted_towns'], ['Gudur'])

    def test_region_scope_covers_its_towns(self):
        c = signed_in('regional_admin', email='r@univerin.in')
        acc = AdminAccount.objects.get(email='r@univerin.in')
        acc.scope_regions = [self.south.id]
        acc.save()
        d = c.get(API + 'geography/').data
        self.assertEqual(sorted(t['name'] for t in d['towns']), ['Kavali', 'Nellore'])
        dash = c.get(API + 'dashboard/').data
        self.assertEqual(dash['kpis']['orders']['value'], 2)
        self.assertEqual(c.get(API + 'dashboard/?town=Ongole').status_code, 403)

    def test_invite_with_region_only_within_own(self):
        c = signed_in('regional_admin', email='r@univerin.in')
        acc = AdminAccount.objects.get(email='r@univerin.in')
        acc.scope_regions = [self.south.id]
        acc.save()
        body = {'email': 't@univerin.in', 'full_name': 'T', 'role': 'town_admin'}
        r = c.post(API + 'invitations/', {**body, 'scope_regions': [self.north.id]}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 403)
        r = c.post(API + 'invitations/', {**body, 'scope_towns': ['Kavali']}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 201)
        r = c.post(API + 'invitations/', {**body, 'email': 'u@univerin.in', 'scope_regions': [self.south.id]},
                   format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 201)

    def test_only_super_admin_edits(self):
        c = signed_in('regional_admin', scope_all=True, email='r@univerin.in')
        r = c.post(API + 'towns/', {'name': 'Gudur'}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 403)
        boss = signed_in('super_admin', scope_all=True, email='s@univerin.in')
        r = boss.post(API + 'towns/', {'name': 'gudur', 'region_id': self.south.id, 'status': 'launching'}, format='json',
                      HTTP_X_ADMIN_CSRF=csrf(boss))
        self.assertEqual(r.status_code, 201)
        t = Town.objects.get(name='Gudur')
        r = boss.patch(API + f'towns/{t.id}/', {'status': 'live'}, format='json', HTTP_X_ADMIN_CSRF=csrf(boss))
        self.assertEqual(r.status_code, 200)
        t.refresh_from_db()
        self.assertEqual(t.status, 'live')
        self.assertIsNotNone(t.launched_on)
        self.assertEqual(boss.post(API + 'regions/', {'name': 'nellore region'}, format='json',
                                   HTTP_X_ADMIN_CSRF=csrf(boss)).status_code, 400)
