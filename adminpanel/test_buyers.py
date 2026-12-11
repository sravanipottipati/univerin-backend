from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.models import Order, Refund
from users.models import User
from vendors.models import Vendor

from .models import AuditLog, BuyerHold
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class BuyerTests(TestCase):
    def setUp(self):
        self.kiran = User.objects.create(full_name='Kiran', phone_number='9700000001', user_type='buyer', town='Nellore')
        self.priya = User.objects.create(full_name='Priya', phone_number='9700000002', user_type='buyer', town='Kavali')
        self.visitor = User.objects.create(full_name='Visitor', phone_number='9700000003', user_type='buyer', town='Ongole')
        owner = User.objects.create(full_name='O', phone_number='9700000009', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Nellore')
        o1 = Order.objects.create(buyer=self.kiran, vendor=self.shop, total_amount=Decimal('500'), status='delivered', delivery_address='x', payment_mode='cod')
        Order.objects.create(buyer=self.kiran, vendor=self.shop, total_amount=Decimal('300'), status='delivered', delivery_address='x', payment_mode='cod')
        Order.objects.create(buyer=self.kiran, vendor=self.shop, total_amount=Decimal('200'), status='cancelled', delivery_address='x', payment_mode='cod')
        Order.objects.create(buyer=self.visitor, vendor=self.shop, total_amount=Decimal('150'), status='delivered', delivery_address='x', payment_mode='cod')
        Refund.objects.create(order=o1, requested_by=self.kiran, reason='cold', status='requested')

    def test_totals_are_exact(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'buyers/?q=kiran').data['buyers'][0]
        self.assertEqual((d['orders'], d['spent'], d['refunds']), (3, '800.00', 1))

    def test_scope_includes_people_who_ordered_in_town(self):
        c = signed_in('town_admin', towns=['Nellore'])
        names = sorted(b['name'] for b in c.get(API + 'buyers/').data['buyers'])
        self.assertEqual(names, ['Kiran', 'Visitor'])  # Priya lives in Kavali and never ordered here
        self.assertEqual(c.get(API + f'buyers/{self.priya.id}/').status_code, 404)

    def test_detail_and_notes(self):
        c = signed_in('support', scope_all=True)
        d = c.get(API + f'buyers/{self.kiran.id}/').data
        self.assertEqual(len(d['orders_list']), 3)
        self.assertEqual(d['refunds_list'][0]['stage'], 'requested')
        r = c.post(API + f'buyers/{self.kiran.id}/notes/', {'text': 'Called about cold food'}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 201)

    def test_hold_blocks_new_orders_only(self):
        support = signed_in('support', scope_all=True, email='s@univerin.in')
        self.assertEqual(support.post(API + f'buyers/{self.kiran.id}/hold/', {'reason': 'Many fake refund claims'},
                                      format='json', HTTP_X_ADMIN_CSRF=csrf(support)).status_code, 403)
        town = signed_in('town_admin', towns=['Nellore'], email='t@univerin.in')
        self.assertEqual(town.post(API + f'buyers/{self.kiran.id}/hold/', {'reason': 'Many fake refund claims'},
                                   format='json', HTTP_X_ADMIN_CSRF=csrf(town)).status_code, 403)  # Super Admin only for now
        c = signed_in('super_admin', scope_all=True, email='b@univerin.in')
        r = c.post(API + f'buyers/{self.kiran.id}/hold/', {'reason': 'Many fake refund claims'}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 200)
        app = APIClient()
        app.force_authenticate(self.kiran)
        r = app.post('/api/orders/place/', {'vendor_id': str(self.shop.id), 'items': []}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('on hold', r.data['error'])
        self.assertEqual(app.get('/api/orders/mine/').status_code, 200)  # can still see orders
        r = c.post(API + f'buyers/{self.kiran.id}/release/', {'reason': 'Spoke to buyer, resolved'}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(BuyerHold.objects.exists())
        self.assertEqual(AuditLog.objects.filter(action__in=['buyer_hold', 'buyer_release']).count(), 2)
