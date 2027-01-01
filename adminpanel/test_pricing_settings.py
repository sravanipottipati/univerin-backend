"""Super Admin pricing settings (founder, 1 Jan 2027)."""
from django.test import TestCase, override_settings

from billing.models import PricingSettings
from .models import AuditLog
from .test_alerts_reports import csrf
from .test_dashboard import API, signed_in

GOOD = {'markup_rate': '20', 'rider_rate': '10', 'rider_minimum': '25', 'rider_per_km': '10', 'gateway_rate': '2',
        'gateway_gst_rate': '18', 'mov_bands': [['2', '199'], ['6', '199'], ['8', '499'], ['10', '799']],
        'round_rupee': True, 'reason': 'As per founder document'}


@override_settings(DEBUG=False)
class PricingSettingsTests(TestCase):
    def post(self, c, body):
        return c.post(API + 'pricing-settings/', body, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    def test_defaults_and_examples(self):
        d = signed_in('super_admin', scope_all=True).get(API + 'pricing-settings/').data
        self.assertEqual(float(d['current']['markup_rate']), 20.0)
        self.assertEqual(d['examples'][0]['fee_b'], '15.00')          # Rs 150, 3 km: buyer pays the shortfall
        self.assertEqual(d['examples'][0]['rider_b'], '30.00')
        self.assertTrue(d['can_edit'])

    def test_super_admin_saves_a_new_version(self):
        c = signed_in('super_admin', scope_all=True)
        self.assertEqual(self.post(c, {**GOOD, 'reason': ''}).status_code, 400)
        self.assertEqual(self.post(c, {**GOOD, 'markup_rate': '150'}).status_code, 400)
        self.assertEqual(self.post(c, GOOD).status_code, 200)
        self.assertEqual(self.post(c, {**GOOD, 'rider_minimum': '30'}).status_code, 200)
        self.assertEqual(list(PricingSettings.objects.values_list('version', flat=True)), [2, 1])
        self.assertTrue(AuditLog.objects.filter(action='pricing_settings_change').exists())

    def test_others_cannot_change(self):
        c = signed_in('regional_admin', scope_all=True)
        r = self.post(c, GOOD)
        self.assertEqual(r.status_code, 403)
