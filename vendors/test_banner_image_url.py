from django.test import SimpleTestCase

from vendors.models import Vendor
from vendors.serializers import VendorSerializer


class BannerImageUrlTest(SimpleTestCase):
    """The app can only show a shop photo from a full https address."""

    def test_banner_image_is_full_https_url(self):
        vendor = Vendor(banner_image='univerin/shop_banners/test-banner')
        url = VendorSerializer().get_banner_image(vendor)
        self.assertTrue(url.startswith('https://'), url)
        self.assertIn('univerin/shop_banners/test-banner', url)

    def test_full_address_stays_https(self):
        vendor = Vendor(banner_image='http://res.cloudinary.com/ci/image/upload/x.jpg')
        self.assertEqual(VendorSerializer().get_banner_image(vendor),
                         'https://res.cloudinary.com/ci/image/upload/x.jpg')

    def test_no_banner_image_gives_none(self):
        self.assertIsNone(VendorSerializer().get_banner_image(Vendor()))
