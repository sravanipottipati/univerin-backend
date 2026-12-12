from django.test import TestCase

# Create your tests here.


class MyAgreementTests(__import__('django.test', fromlist=['TestCase']).TestCase):
    def test_restaurant_sees_terms(self):
        from rest_framework.test import APIClient
        from users.models import User
        from vendors.models import Vendor
        owner = User.objects.create(full_name='O', phone_number='9870000001', user_type='vendor')
        Vendor.objects.create(user=owner, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur')
        c = APIClient(); c.force_authenticate(owner)
        d = c.get('/api/billing/my-agreement/').data
        self.assertEqual(d['in_use'], 'current')
        self.assertEqual(d['current_terms']['commission'], '20%')
        self.assertEqual(d['new_terms']['commission'], '10%')
        buyer = User.objects.create(full_name='B', phone_number='9870000002', user_type='buyer')
        c.force_authenticate(buyer)
        self.assertEqual(c.get('/api/billing/my-agreement/').status_code, 403)
