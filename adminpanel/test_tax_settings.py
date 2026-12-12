from decimal import Decimal

from django.test import TestCase, override_settings

from billing.config import active_config, rules_from_config
from billing.models import PricingConfig

from .models import AuditLog
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class TaxSettingsTests(TestCase):
    def test_super_admin_switches_delivery_gst_to_fee_only(self):
        c = signed_in('super_admin', scope_all=True)
        d = c.get(API + 'settings/gst/').data
        self.assertEqual(d['delivery_value_method'], 'fee_plus_contribution')
        self.assertEqual(d['example']['delivery_gst'], '1.45')  # 5% of (20 + 9)
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        self.assertEqual(c.put(API + 'settings/gst/', {'delivery_value_method': 'fee_only'}, format='json', **h).status_code, 400)  # reason
        r = c.put(API + 'settings/gst/', {'delivery_value_method': 'fee_only', 'reason': 'Founder: 5% on the delivery fee only'}, format='json', **h)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['example']['delivery_gst'], '1.00')
        rules = rules_from_config(active_config())
        self.assertEqual(rules.delivery_value_method, 'fee_only')
        self.assertEqual(rules.delivery_bands[0], (Decimal('2.00'), Decimal('20.00')))
        self.assertEqual(rules.restaurant_gst_rate, Decimal('5'))
        self.assertTrue(AuditLog.objects.filter(action='gst_settings_changed').exists())
        self.assertEqual(c.put(API + 'settings/gst/', {'delivery_value_method': 'fee_only', 'reason': 'again same'}, format='json', **h).status_code, 400)
        bad = c.put(API + 'settings/gst/', {'rates': {'delivery_gst_rate': '40'}, 'reason': 'typo test'}, format='json', **h)
        self.assertEqual(bad.status_code, 400)

    def test_others_cannot_change(self):
        c = signed_in('regional_admin', towns=['Kodur'])
        self.assertFalse(c.get(API + 'settings/gst/').data['editable'])
        h = {'HTTP_X_ADMIN_CSRF': c.get(API + 'auth/me/').data['csrf']}
        r = c.put(API + 'settings/gst/', {'delivery_value_method': 'fee_only', 'reason': 'try it'}, format='json', **h)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(PricingConfig.objects.count(), 0)
