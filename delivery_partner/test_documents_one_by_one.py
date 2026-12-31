"""31 Dec 2026: the rider app sends each document alone, then submits with no files."""
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from users.models import User


class OneByOne(TestCase):
    def test_submit_without_files_moves_to_checking_when_all_are_there(self):
        u = User.objects.create(full_name='R', phone_number='9000099001', user_type='delivery_partner')
        DeliveryPartner.objects.create(user=u, vehicle_type='bike', vehicle_number='AP04AB1234', aadhaar_document='a/1',
                                       driving_licence_document='d/1', selfie_photo='s/1')
        c = APIClient(); c.force_authenticate(u)
        r = c.post('/api/dp/onboarding/documents/', {}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['status'], 'pending_verification')

    def test_submit_with_missing_documents_stays(self):
        u = User.objects.create(full_name='R2', phone_number='9000099002', user_type='delivery_partner')
        c = APIClient(); c.force_authenticate(u)
        r = c.post('/api/dp/onboarding/documents/', {}, format='json')
        self.assertEqual((r.status_code, r.data['status'], r.data['has_all_documents']), (200, 'pending_kyc', False))
