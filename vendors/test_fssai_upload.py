from io import BytesIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Vendor


def jpeg():
    buf = BytesIO()
    Image.new('RGB', (20, 20), 'white').save(buf, 'JPEG')
    return SimpleUploadedFile('cert.jpg', buf.getvalue(), content_type='image/jpeg')


class FssaiUploadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(full_name='Owner', phone_number='9950000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=self.user, shop_name='Shop', category='restaurant',
                                          phone_number='9', address='x', town='Nellore')
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def test_rejects_non_image(self):
        bad = SimpleUploadedFile('cert.txt', b'hello', content_type='text/plain')
        r = self.c.patch('/api/vendors/myshop/', {'fssai_certificate': bad}, format='multipart')
        self.assertEqual(r.status_code, 400)

    def test_saves_photo(self):
        with mock.patch('cloudinary_storage.storage.MediaCloudinaryStorage._save', return_value='fssai_certificates/cert'):
            r = self.c.patch('/api/vendors/myshop/', {'fssai_certificate': jpeg()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.shop.refresh_from_db()
        self.assertTrue(self.shop.fssai_certificate)
