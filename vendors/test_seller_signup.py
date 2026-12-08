"""Seller signup (Dec 2026): food business types, bank and FSSAI details,
shop timings, MOV default, 20% commission, and private bank data."""
from decimal import Decimal

from django.test import TestCase
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from orders.commission import PLATFORM_COMMISSION_RATE
from users.models import User
from vendors.models import Vendor
from vendors.serializers import (
    VendorOwnerSerializer, VendorRegisterSerializer, VendorSerializer,
)

PRIVATE_FIELDS = {'bank_account_name', 'bank_account_number', 'bank_ifsc_code', 'bank_name', 'pan'}


class SellerSignupTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(phone_number='9000000010', full_name='Test Owner', user_type='vendor')
        self.request = Request(APIRequestFactory().get('/api/vendors/myshop/'))
        self.request.user = self.user

    def payload(self, **extra):
        data = {
            'shop_name': 'Sri Annapurna Cafe', 'category': 'cafe', 'phone_number': '9000000010',
            'address': 'Main Road', 'town': 'Railway Kodur', 'state': 'Andhra Pradesh',
            'latitude': 14.2, 'longitude': 79.2, 'delivery_type': 'delivery',
            'estimated_delivery_time': 30, 'delivery_radius': 6, 'fssai_number': '12345678901234',
            'bank_account_name': 'Test Owner', 'bank_name': 'SBI',
            'bank_account_number': '123456789012', 'bank_ifsc_code': 'SBIN0001234',
            'opening_time': '9:00 AM', 'closing_time': '9:00 PM', 'weekly_off': 'Monday',
        }
        data.update(extra)
        return data

    def register(self, **extra):
        s = VendorRegisterSerializer(data=self.payload(**extra), context={'request': self.request})
        self.assertTrue(s.is_valid(), s.errors)
        return s.save()

    def test_new_business_types_accepted(self):
        for cat in ('restaurant', 'bakery', 'cafe', 'juice_shop'):
            s = VendorRegisterSerializer(data=self.payload(category=cat), context={'request': self.request})
            self.assertTrue(s.is_valid(), (cat, s.errors))

    def test_bank_timings_saved_and_mov_defaults_to_350(self):
        v = self.register()
        self.assertEqual(v.bank_account_number, '123456789012')
        self.assertEqual(v.bank_ifsc_code, 'SBIN0001234')
        self.assertEqual((v.opening_time, v.closing_time, v.weekly_off), ('9:00 AM', '9:00 PM', 'Monday'))
        self.assertEqual(v.min_order, Decimal('350'))

    def test_public_shop_data_hides_bank_details_and_pan(self):
        v = self.register()
        public = VendorSerializer(v, context={'request': self.request}).data
        self.assertFalse(PRIVATE_FIELDS & set(public), 'private fields leaked')
        self.assertIn('gstin', public)
        self.assertIn('opening_time', public)

    def test_owner_sees_bank_details(self):
        owner = VendorOwnerSerializer(self.register(), context={'request': self.request}).data
        self.assertTrue(PRIVATE_FIELDS <= set(owner))
        self.assertEqual(owner['bank_account_number'], '123456789012')

    def test_commission_is_20_percent_for_all(self):
        self.assertEqual(PLATFORM_COMMISSION_RATE, Decimal('20.0'))


class SellerSignupMultipartTests(TestCase):
    """The app sends the signup form as multipart (to include the FSSAI photo)."""

    def test_register_view_accepts_multipart_form(self):
        from rest_framework.test import APIClient
        user = User.objects.create_user(phone_number='9000000011', full_name='Form Owner', user_type='vendor')
        client = APIClient()
        client.force_authenticate(user)
        form = {
            'shop_name': 'Fresh Juice Point', 'category': 'juice_shop', 'phone_number': '9000000011',
            'address': 'Bus Stand Road', 'town': 'Railway Kodur', 'state': 'Andhra Pradesh',
            'latitude': '14.2', 'longitude': '79.2', 'delivery_type': 'delivery',
            'estimated_delivery_time': '30', 'delivery_radius': '6', 'min_order': '350',
            'fssai_number': '12345678901234', 'gstin': '', 'pan': 'ABCDE1234F',
            'bank_account_name': 'Form Owner', 'bank_name': 'SBI',
            'bank_account_number': '123456789012', 'bank_ifsc_code': 'SBIN0001234',
            'opening_time': '10:00 AM', 'closing_time': '10:30 PM', 'weekly_off': 'None',
        }
        res = client.post('/api/vendors/register/', form, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['vendor']['bank_account_number'], '123456789012')
        v = Vendor.objects.get(owner=user) if hasattr(Vendor, 'owner') else Vendor.objects.get(user=user)
        self.assertEqual((v.category, v.closing_time, v.min_order), ('juice_shop', '10:30 PM', Decimal('350')))
