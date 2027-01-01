from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Vendor

from .models import AuditLog
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class RestaurantTests(TestCase):
    def setUp(self):
        self.n = 0
        self.pending = self.shop('New Dosa Corner', 'Nellore', status='pending')
        self.live = self.shop('Nellore Biryani', 'Nellore', bank='123456789012', pan='ABCDE1234F')
        self.kavali = self.shop('Kavali Tiffins', 'Kavali')

    def shop(self, name, town, status='approved', bank='', pan=''):
        self.n += 1
        u = User.objects.create(full_name=f'Owner {self.n}', phone_number=f'91000{self.n:05d}', user_type='vendor')
        return Vendor.objects.create(user=u, shop_name=name, category='restaurant', phone_number='9100099999',
                                     address='x', town=town, status=status, bank_account_number=bank, pan=pan)

    def act(self, c, v, action, reason='Checked documents in person', csrf=None):
        csrf = csrf or c.get(API + 'auth/me/').data['csrf']
        return c.post(API + f'restaurants/{v.id}/{action}/', {'reason': reason}, format='json', HTTP_X_ADMIN_CSRF=csrf)

    def test_list_scoped_and_pending_first(self):
        c = signed_in('town_admin', towns=['Nellore'])
        d = c.get(API + 'restaurants/').data
        self.assertEqual([r['shop_name'] for r in d['restaurants']], ['New Dosa Corner', 'Nellore Biryani'])
        self.assertEqual(d['counts']['pending'], 1)
        self.assertEqual(c.get(API + f'restaurants/{self.kavali.id}/').status_code, 404)
        self.assertEqual(c.get(API + 'restaurants/?town=Kavali').status_code, 403)

    def test_search_and_filter(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(c.get(API + 'restaurants/?q=tiffin').data['total'], 1)
        self.assertEqual(c.get(API + 'restaurants/?state=pending').data['total'], 1)
        self.assertEqual(c.get(API + 'restaurants/?state=live').data['total'], 2)

    def test_detail_masks_bank_and_pan(self):
        # Founder, 1 Jan 2027: only the Super Admin sees them in full (test_restaurant_control).
        c = signed_in('regional_admin', scope_all=True)
        d = c.get(API + f'restaurants/{self.live.id}/').data
        self.assertEqual(d['compliance']['bank_account'], '••••••••9012')
        self.assertEqual(d['compliance']['pan'], '••••••234F')
        self.assertNotIn('123456789012', str(d))

    def test_approve_needs_reason_and_is_audited(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.act(c, self.pending, 'approve', reason='').status_code, 400)
        r = self.act(c, self.pending, 'approve')
        self.assertEqual(r.status_code, 200)
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.status, 'approved')
        log = AuditLog.objects.get(action='restaurant_approve')
        self.assertEqual(log.entity_id, str(self.pending.id))
        self.assertEqual(log.before['state'], 'pending')
        self.assertEqual(self.act(c, self.pending, 'approve').status_code, 400)  # already approved

    def test_admin_opens_a_switched_off_shop(self):
        """Founder, 1 Jan 2027: the owner forgot to switch the shop to Open."""
        c = signed_in('super_admin', scope_all=True)
        self.live.is_open = False
        self.live.save(update_fields=['is_open'])
        self.assertEqual(self.act(c, self.live, 'open_shop').status_code, 200)
        self.live.refresh_from_db()
        self.assertTrue(self.live.is_open)
        self.assertEqual(self.act(c, self.live, 'open_shop').status_code, 400)     # already open

    def test_suspend_hides_from_buyers_and_reinstate(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.act(c, self.live, 'suspend').status_code, 200)
        self.live.refresh_from_db()
        self.assertFalse(self.live.is_visible)
        self.assertFalse(Vendor.objects.filter(status='approved', is_visible=True, id=self.live.id).exists())
        self.assertEqual(self.act(c, self.live, 'suspend').status_code, 400)
        self.assertEqual(self.act(c, self.live, 'reinstate').status_code, 200)
        self.live.refresh_from_db()
        self.assertTrue(self.live.is_visible)

    def test_view_only_roles_cannot_change(self):
        c = signed_in('support', scope_all=True)
        self.assertEqual(c.get(API + 'restaurants/').status_code, 200)
        self.assertEqual(self.act(c, self.pending, 'approve').status_code, 403)

    def test_town_admin_cannot_touch_other_town(self):
        c = signed_in('town_admin', towns=['Nellore'])
        self.assertEqual(self.act(c, self.kavali, 'suspend').status_code, 404)

    def test_needs_sign_in(self):
        self.assertIn(APIClient().get(API + 'restaurants/').status_code, (401, 403))


@override_settings(DEBUG=False)
class CertificateUploadTests(TestCase):
    def test_admin_uploads_certificate(self):
        from io import BytesIO
        from unittest import mock
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        u = User.objects.create(full_name='O', phone_number='9960000001', user_type='vendor')
        v = Vendor.objects.create(user=u, shop_name='Shop', category='restaurant', phone_number='9', address='x', town='Nellore')
        buf = BytesIO()
        Image.new('RGB', (10, 10)).save(buf, 'JPEG')
        c = signed_in('super_admin', scope_all=True)
        csrf = c.get(API + 'auth/me/').data['csrf']
        support = signed_in('support', scope_all=True, email='s@univerin.in')
        r = support.post(API + f'restaurants/{v.id}/fssai-certificate/',
                         {'file': SimpleUploadedFile('c.jpg', buf.getvalue(), content_type='image/jpeg')},
                         format='multipart', HTTP_X_ADMIN_CSRF=support.get(API + 'auth/me/').data['csrf'])
        self.assertEqual(r.status_code, 403)
        with mock.patch('cloudinary_storage.storage.MediaCloudinaryStorage._save', return_value='fssai_certificates/c'):
            r = c.post(API + f'restaurants/{v.id}/fssai-certificate/',
                       {'file': SimpleUploadedFile('c.jpg', buf.getvalue(), content_type='image/jpeg')},
                       format='multipart', HTTP_X_ADMIN_CSRF=csrf)
        self.assertEqual(r.status_code, 200, r.data)
        v.refresh_from_db()
        self.assertTrue(v.fssai_certificate)
        self.assertTrue(AuditLog.objects.filter(action='restaurant_fssai_uploaded').exists())


@override_settings(DEBUG=False)
class SuspendApprovalTests(TestCase):
    def setUp(self):
        u = User.objects.create(full_name='O', phone_number='9980000001', user_type='vendor')
        self.v = Vendor.objects.create(user=u, shop_name='Rajampet Meals', category='restaurant', phone_number='9',
                                       address='x', town='Rajampet')

    def post(self, c, url, **body):
        return c.post(API + url, body, format='json', HTTP_X_ADMIN_CSRF=c.get(API + 'auth/me/').data['csrf'])

    def test_town_admin_request_then_senior_approves(self):
        town = signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        r = self.post(town, f'restaurants/{self.v.id}/suspend/', reason='Food safety complaint from 3 buyers')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['requested'])
        self.v.refresh_from_db()
        self.assertTrue(self.v.is_visible)  # still live until approved
        self.assertEqual(self.post(town, f'restaurants/{self.v.id}/suspend/', reason='again please').status_code, 400)
        req = town.get(API + 'approvals/').data['requests'][0]
        self.assertFalse(req['can_decide'])  # cannot approve own request
        self.assertEqual(self.post(town, f"approvals/{req['id']}/approve/", reason='ok ok ok').status_code, 403)
        boss = signed_in('super_admin', scope_all=True, email='b@univerin.in')
        r = self.post(boss, f"approvals/{req['id']}/approve/", reason='Checked complaints')
        self.assertEqual(r.status_code, 200)
        self.v.refresh_from_db()
        self.assertFalse(self.v.is_visible)
        self.assertTrue(AuditLog.objects.filter(action='restaurant_suspend', actor__email='b@univerin.in').exists())

    def test_senior_suspends_directly(self):
        boss = signed_in('super_admin', scope_all=True)
        r = self.post(boss, f'restaurants/{self.v.id}/suspend/', reason='Food safety complaint')
        self.assertNotIn('requested', r.data)
        self.v.refresh_from_db()
        self.assertFalse(self.v.is_visible)

    def test_withdraw(self):
        town = signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        self.post(town, f'restaurants/{self.v.id}/suspend/', reason='Food safety complaint')
        rid = town.get(API + 'approvals/').data['requests'][0]['id']
        self.assertEqual(self.post(town, f'approvals/{rid}/withdraw/').status_code, 200)
