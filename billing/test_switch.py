from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings

from billing.config import billing_v2_enabled


class BillingSwitchTests(SimpleTestCase):
    @override_settings(BILLING_V2_ENABLED=False, BILLING_V2_TEST_PHONES=())
    def test_off_for_everyone(self):
        self.assertFalse(billing_v2_enabled(SimpleNamespace(phone_number='9876543210')))
        self.assertFalse(billing_v2_enabled())

    @override_settings(BILLING_V2_ENABLED=False, BILLING_V2_TEST_PHONES=('9876543210',))
    def test_on_only_for_test_phones(self):
        self.assertTrue(billing_v2_enabled(SimpleNamespace(phone_number='9876543210')))
        self.assertFalse(billing_v2_enabled(SimpleNamespace(phone_number='9000000000')))
        self.assertFalse(billing_v2_enabled(SimpleNamespace(phone_number=None)))
        self.assertFalse(billing_v2_enabled())

    @override_settings(BILLING_V2_ENABLED=True, BILLING_V2_TEST_PHONES=())
    def test_on_for_everyone(self):
        self.assertTrue(billing_v2_enabled(SimpleNamespace(phone_number='9000000000')))
        self.assertTrue(billing_v2_enabled())
