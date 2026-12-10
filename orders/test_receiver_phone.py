import uuid
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Vendor, Product
from orders.models import Order
from orders.receiver_phone import clean_receiver_phone, contact_phone


class CleanReceiverPhoneTests(SimpleTestCase):

    def test_blank_values_mean_no_receiver(self):
        for value in (None, '', '   '):
            self.assertEqual(clean_receiver_phone(value), '')

    def test_accepts_common_formats(self):
        for value in ('9876543210', '+91 98765 43210', '919876543210', '09876543210', '98765-43210'):
            self.assertEqual(clean_receiver_phone(value), '9876543210')

    def test_rejects_invalid_numbers(self):
        for value in ('12345', '5876543210', '98765432101', 'abcdefghij'):
            with self.assertRaises(ValueError):
                clean_receiver_phone(value)


class ReceiverPhoneOrderTests(TestCase):

    def setUp(self):
        self.buyer = User.objects.create(
            full_name="Receiver Test Buyer", phone_number="9000000201", user_type="buyer",
        )
        seller = User.objects.create(
            full_name="Receiver Test Seller", phone_number="9000000202", user_type="vendor",
        )
        self.dp = User.objects.create(
            full_name="Receiver Test DP", phone_number="9000000203", user_type="delivery_partner",
        )
        self.vendor = Vendor.objects.create(
            user=seller, shop_name="Receiver Test Shop", category="restaurant",
            phone_number="9000000202", address="Shop Address", town="Test Town",
            status="approved", bank_account_number="1234567890", bank_ifsc_code="TEST0001234",
            latitude=Decimal("17.3850"), longitude=Decimal("78.4867"),
        )
        self.product = Product.objects.create(
            vendor=self.vendor, name="Receiver Test Product",
            price=Decimal("100.00"), gst_percentage=Decimal("0"),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.buyer)

    def payload(self, **extra):
        data = {
            "vendor_id": str(self.vendor.pk),
            "client_request_id": str(uuid.uuid4()),
            "delivery_address": "Test Delivery Address",
            "delivery_latitude": 17.385,
            "delivery_longitude": 78.4867,
            "payment_mode": "cod",
            "items": [{"product_id": str(self.product.pk), "quantity": 1}],
        }
        data.update(extra)
        return data

    @patch("orders.views.create_notification")
    def test_order_saves_receiver_phone(self, _notify):
        res = self.client.post("/api/orders/place/", self.payload(receiver_phone="+91 98765 43210"), format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(Order.objects.get().receiver_phone, "9876543210")

    @patch("orders.views.create_notification")
    def test_order_without_receiver_phone_still_works(self, _notify):
        res = self.client.post("/api/orders/place/", self.payload(), format="json")
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get()
        self.assertEqual(order.receiver_phone, "")
        self.assertEqual(contact_phone(order), "9000000201")

    @patch("orders.views.create_notification")
    def test_invalid_receiver_phone_is_rejected(self, _notify):
        res = self.client.post("/api/orders/place/", self.payload(receiver_phone="12345"), format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Order.objects.count(), 0)

    def _active_order(self, receiver_phone):
        return Order.objects.create(
            order_number="UNI-RCV-001", buyer=self.buyer, vendor=self.vendor,
            status="dispatched", total_amount=Decimal("100.00"),
            delivery_address="Test Delivery Address", receiver_phone=receiver_phone,
            delivery_partner=self.dp, dp_status="picked_up",
        )

    def test_delivery_partner_sees_receiver_phone(self):
        self._active_order("9876543210")
        dp_client = APIClient()
        dp_client.force_authenticate(user=self.dp)
        res = dp_client.get("/api/dp/orders/active/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["contact_phone"], "9876543210")
        self.assertTrue(res.data["is_receiver_phone"])
        self.assertEqual(res.data["customer_name"], "Receiver Test Buyer")

    def test_delivery_partner_falls_back_to_buyer_phone(self):
        self._active_order("")
        dp_client = APIClient()
        dp_client.force_authenticate(user=self.dp)
        res = dp_client.get("/api/dp/orders/active/")
        self.assertEqual(res.data["contact_phone"], "9000000201")
        self.assertFalse(res.data["is_receiver_phone"])
