import io
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from adminpanel.alerts import find_problems
from adminpanel.test_dashboard import API, signed_in
from users.models import AppErrorEvent, AppErrorGroup, Feedback, User


def png():
    from PIL import Image
    b = io.BytesIO(); Image.new('RGB', (4, 4), 'red').save(b, 'PNG')
    return SimpleUploadedFile('shot.png', b.getvalue(), content_type='image/png')


@override_settings(DEBUG=False, CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'errs'}})
class AppErrorTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Ravi', phone_number='9970000001', user_type='buyer', town='Rajampet')
        self.app = APIClient(); self.app.force_authenticate(self.buyer)

    def report(self, code, message='TypeError: undefined is not an object (evaluating x.price)', client=None, **kw):
        return (client or self.app).post('/api/users/app-errors/', {'code': code, 'message': message, 'fatal': True,
            'stack': 'at CartScreen (index.js:120:5)\nat render (index.js:10:2)', 'screen': 'Cart',
            'app_version': '1.0.7', 'platform': 'android 14', 'device': 'Redmi Note 12', **kw}, format='json')

    def test_reports_are_grouped_and_counted(self):
        self.assertEqual(self.report('E-AAAA1').status_code, 201)
        self.report('E-AAAA2', message='TypeError: undefined is not an object (evaluating x.price)', stack='at CartScreen (index.js:121:9)\nat render (index.js:11:4)')
        self.assertEqual(self.report('E-AAAA2').status_code, 200)           # same report again: not counted twice
        self.assertEqual(self.report('E-BBBB1', client=APIClient(), message='Network error 503').status_code, 201)  # before login
        self.assertEqual(AppErrorGroup.objects.count(), 2)
        g = AppErrorGroup.objects.get(screen='Cart', count=2)
        e = AppErrorEvent.objects.get(code='E-AAAA1')
        self.assertEqual((e.role, e.town, e.fatal, e.user), ('buyer', 'Rajampet', True, self.buyer))
        self.assertEqual(self.report('bad').status_code, 400)
        # admin page, search by code, alert
        c = signed_in('super_admin', scope_all=True)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        d = c.get(API + 'app-errors/').data
        row = next(x for x in d['groups'] if x['id'] == g.id)
        self.assertEqual((row['count'], row['users'], row['fatal'], row['new']), (2, 1, 2, True))
        self.assertEqual(c.get(API + 'app-errors/?code=e-aaaa1').data['found']['who'], 'Ravi')
        self.assertIn(f'app_error:{g.id}', find_problems())
        self.assertEqual(len(c.get(API + f'app-errors/{g.id}/').data['events']), 2)
        c.post(API + f'app-errors/{g.id}/', {'resolved': True}, format='json', **h)
        self.assertNotIn(g.id, [x['id'] for x in c.get(API + 'app-errors/').data['groups']])
        self.report('E-AAAA3')                                               # happens again: open again
        self.assertIn(g.id, [x['id'] for x in c.get(API + 'app-errors/').data['groups']])

    def test_one_phone_cannot_flood(self):
        for i in range(31):
            self.report(f'E-F{i:04d}', message=f'boom {i}')
        self.assertEqual(AppErrorEvent.objects.count(), 30)

    @patch('cloudinary.uploader.upload', return_value={'public_id': 'univerin/feedback/x', 'version': 1, 'type': 'upload', 'resource_type': 'image', 'format': 'png'})
    def test_feedback_with_screenshots_and_code(self, up):
        r = self.app.post('/api/users/feedback/', {'kind': 'problem', 'message': 'App closed on cart', 'rating': '2',
                                                   'error_code': 'e-aaaa1', 'photo': [png(), png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.data)
        f = Feedback.objects.get()
        self.assertEqual((f.rating, f.error_code, f.photos.count()), (2, 'E-AAAA1', 2))
        r = self.app.post('/api/users/feedback/', {'kind': 'problem', 'message': 'four', 'photo': [png() for _ in range(4)]}, format='multipart')
        self.assertEqual(r.status_code, 400)
        r = self.app.post('/api/users/feedback/', {'kind': 'idea', 'message': 'json still works', 'rating': 5}, format='json')
        self.assertEqual(r.status_code, 201)
        c = signed_in('super_admin', scope_all=True)
        rows = c.get(API + 'feedback/').data
        rows = rows.get('results', rows.get('feedback', rows)) if isinstance(rows, dict) else rows
        self.assertTrue(any(len(x['photos']) == 2 and x['error_code'] == 'E-AAAA1' for x in rows))
