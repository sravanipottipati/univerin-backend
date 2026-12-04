from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory

from vendors.models import Vendor
from vendors.views import NearbyShopsView, ShopDetailView, ShopProductsView


class ShopVisibilityTests(SimpleTestCase):

    def setUp(self):
        self.factory = APIRequestFactory()

    @patch("vendors.views.Vendor.objects.filter")
    def test_nearby_shops_visibility_filter(self, mock_filter):
        mock_filter.return_value = []

        response = NearbyShopsView.as_view()(
            self.factory.get("/api/vendors/nearby-shops/")
        )

        self.assertEqual(response.status_code, 200)
        mock_filter.assert_called_once_with(
            status="approved",
            is_visible=True,
        )

    @patch("vendors.views.Vendor.objects.get")
    def test_shop_details_visibility_filter(self, mock_get):
        mock_get.side_effect = Vendor.DoesNotExist

        response = ShopDetailView.as_view()(
            self.factory.get("/api/vendors/shop/"),
            vendor_id="00000000-0000-0000-0000-000000000001",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(mock_get.call_args.kwargs["is_visible"], True)

    @patch("vendors.views.Vendor.objects.get")
    def test_shop_products_visibility_filter(self, mock_get):
        mock_get.side_effect = Vendor.DoesNotExist

        response = ShopProductsView.as_view()(
            self.factory.get("/api/vendors/products/"),
            vendor_id="00000000-0000-0000-0000-000000000001",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(mock_get.call_args.kwargs["is_visible"], True)
