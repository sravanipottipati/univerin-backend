"""Feedback from the app, and the admin page that answers it (founder, 18 Dec 2026)."""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from adminpanel.models import AdminRole, AuditLog
from adminpanel.test_dashboard import API, signed_in
from orders.models import Notification, Order
from users.models import Feedback, User
from vendors.models import Vendor

URL = '/api/users/feedback/'


@override_settings(DEBUG=False)
class FeedbackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.buyer = User.objects.create(full_name='Buyer', phone_number='9610000001', user_type='buyer', town='Kodur')
        self.rider = User.objects.create(full_name='Ravi', phone_number='9610000002', user_type='delivery_partner', town='Nellore')
        self.owner = User.objects.create(full_name='Owner', phone_number='9610000003', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')

    def send(self, user, **kw):
        c = APIClient(); c.force_authenticate(user)
        return c.post(URL, {'kind': 'idea', 'message': 'Please add tiffins', **kw}, format='json')

    def admin(self, role, **kw):
        c = signed_in(role, email=f'{role}@univerin.in', **kw)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        return lambda path, body=None: (c.get(API + path) if body is None else c.post(API + path, body, format='json', **h))

    def test_everyone_can_send_with_the_right_town(self):
        for u, town in ((self.buyer, 'Kodur'), (self.rider, 'Nellore'), (self.owner, 'Kodur')):
            self.assertEqual(self.send(u, rating=4, app_version='1.0.5').status_code, 201)
            f = Feedback.objects.get(user=u); self.assertEqual((f.town, f.role, f.rating), (town, u.user_type, 4))
        new = User.objects.create(full_name='N', phone_number='9610000004', user_type='buyer')
        Order.objects.create(buyer=new, vendor=self.shop, total_amount=Decimal('9'), delivery_address='x')
        self.send(new); self.assertEqual(Feedback.objects.get(user=new).town, 'Kodur')       # from the last order

    def test_bad_input_and_daily_limit(self):
        for bad in ({'kind': 'x'}, {'message': '  '}, {'rating': 6}, {'rating': '5'}, {'rating': True}):
            self.assertEqual(self.send(self.buyer, **bad).status_code, 400, bad)
        self.assertEqual(APIClient().post(URL, {}, format='json').status_code, 401)
        self.assertEqual(len(self.send(self.buyer, message='a' * 5000).data['message']), 1000)
        self.assertEqual([self.send(self.buyer).status_code for _ in range(10)], [201] * 9 + [429])

    def test_town_admin_sees_only_own_town_and_replies(self):
        self.send(self.buyer, rating=5); self.send(self.rider, kind='problem', rating=2)
        call = self.admin('town_admin', towns=['Kodur'])
        d = call('feedback/').data
        self.assertEqual([f['name'] for f in d['feedback']], ['Buyer']); self.assertEqual((d['new'], d['average']), (1, 5.0))
        other = Feedback.objects.get(user=self.rider).id
        self.assertEqual(call(f'feedback/{other}/done/', {}).status_code, 404)
        fid = d['feedback'][0]['id']
        self.assertEqual(call(f'feedback/{fid}/reply/', {'reply': ' '}).status_code, 400)
        self.assertEqual(call(f'feedback/{fid}/reply/', {'reply': 'Coming soon'}).data['feedback']['status'], 'done')
        self.assertEqual(Notification.objects.get(user=self.buyer, type='feedback').message, 'Coming soon')
        c = APIClient(); c.force_authenticate(self.buyer)
        self.assertEqual(c.get(URL).data[0]['reply'], 'Coming soon')
        self.assertNotIn('replied_by', c.get(URL).data[0])                                  # the admin's name stays inside
        self.assertEqual(call('feedback/?count=1').data, {'new': 0})
        self.assertTrue(AuditLog.objects.filter(action='feedback_reply').exists())

    def test_super_admin_sees_all_with_filters(self):
        self.send(self.buyer); self.send(self.rider, kind='problem', message='App is slow')
        call = self.admin('super_admin', scope_all=True)
        n = lambda q='': len(call('feedback/' + q).data['feedback'])
        self.assertEqual([n(), n('?role=buyer'), n('?kind=problem'), n('?q=slow'), n('?state=done')], [2, 1, 1, 1, 0])

    def test_only_town_admin_and_above(self):
        allowed = {r.key for r in AdminRole.objects.all() if r.allows('feedback.view')}
        self.assertEqual(allowed, {'super_admin', 'regional_admin', 'town_admin'})
        self.assertEqual(self.admin('support', towns=['Kodur'])('feedback/').status_code, 403)
