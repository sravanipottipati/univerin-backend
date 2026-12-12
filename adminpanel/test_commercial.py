from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from billing.commercial import apply_rules
from billing.engine import PricingRules
from orders.models import Order
from users.models import User
from vendors.models import Vendor

from .models import AuditLog, CommercialRule, Region, Town
from .test_dashboard import API, signed_in


def csrf(c):
    return c.get(API + 'auth/me/').data['csrf']


@override_settings(DEBUG=False)
class CommercialRuleTests(TestCase):
    def setUp(self):
        self.region = Region.objects.create(name='Nellore Region')
        self.nellore = Town.objects.create(name='Nellore', region=self.region)
        self.kavali = Town.objects.create(name='Kavali', region=self.region)
        self.ongole = Town.objects.create(name='Ongole')
        owner = User.objects.create(full_name='O', phone_number='9800000001', user_type='vendor')
        owner2 = User.objects.create(full_name='O2', phone_number='9800000002', user_type='vendor')
        owner3 = User.objects.create(full_name='O3', phone_number='9800000003', user_type='vendor')
        self.biryani = Vendor.objects.create(user=owner, shop_name='Biryani', category='restaurant', phone_number='9', address='x', town='Nellore')
        self.tiffins = Vendor.objects.create(user=owner2, shop_name='Tiffins', category='restaurant', phone_number='9', address='x', town='Kavali')
        self.meals = Vendor.objects.create(user=owner3, shop_name='Meals', category='restaurant', phone_number='9', address='x', town='Ongole')
        self.boss = signed_in('super_admin', scope_all=True, email='boss@univerin.in')

    def propose(self, c, **body):
        body.setdefault('change_reason', 'Festival season pricing')
        return c.post(API + 'commercial/rules/', body, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    def act(self, c, rule_id, action, reason='Checked numbers with finance'):
        return c.post(API + f'commercial/rules/{rule_id}/{action}/', {'reason': reason}, format='json', HTTP_X_ADMIN_CSRF=csrf(c))

    def live(self, **kw):
        kw.setdefault('starts_at', timezone.now() - timedelta(days=1))
        kw.setdefault('change_reason', 'x')
        kw.setdefault('status', 'approved')
        from .models import AdminAccount
        kw.setdefault('created_by', AdminAccount.objects.first())
        return CommercialRule.objects.create(**kw)

    def test_precedence_restaurant_town_region_global(self):
        self.live(name='g', rule_type='commission_rate', level='global', value=Decimal('10'))
        self.live(name='r', rule_type='commission_rate', level='region', region=self.region, value=Decimal('9'))
        self.live(name='t', rule_type='commission_rate', level='town', town=self.nellore, value=Decimal('8'))
        self.live(name='v', rule_type='commission_rate', level='restaurant', vendor=self.biryani, value=Decimal('5'))
        base = PricingRules()
        self.assertEqual(apply_rules(base, self.biryani)[0].commission_rate, Decimal('5'))
        self.assertEqual(apply_rules(base, self.tiffins)[0].commission_rate, Decimal('9'))
        self.assertEqual(apply_rules(base, self.meals)[0].commission_rate, Decimal('10'))
        rules, applied = apply_rules(base, self.biryani)
        self.assertEqual(applied[0]['level'], 'restaurant')

    def test_expired_and_future_rules_ignored(self):
        self.live(name='old', rule_type='mov', level='global', value=Decimal('200'),
                  starts_at=timezone.now() - timedelta(days=10), ends_at=timezone.now() - timedelta(days=1))
        self.live(name='future', rule_type='mov', level='global', value=Decimal('500'), starts_at=timezone.now() + timedelta(days=5))
        self.assertEqual(apply_rules(PricingRules(), self.biryani)[0].mov, PricingRules().mov)

    def test_full_flow_draft_submit_approve(self):
        r = self.propose(self.boss, type='commission_rate', level='town', town_id=self.nellore.id, value='8')
        self.assertEqual(r.status_code, 201)
        rid = r.data['id']
        self.assertEqual(self.act(self.boss, rid, 'approve').status_code, 403)  # still a draft
        self.assertEqual(self.act(self.boss, rid, 'submit').status_code, 200)
        self.assertEqual(self.act(self.boss, rid, 'approve').status_code, 403)  # commission: needs a second admin
        reg = signed_in('regional_admin', scope_all=True, email='second@univerin.in')
        self.assertEqual(self.act(reg, rid, 'approve').status_code, 200)
        rule = CommercialRule.objects.get(id=rid)
        self.assertEqual(rule.phase(), 'active')
        self.assertEqual(apply_rules(PricingRules(), self.biryani)[0].commission_rate, Decimal('8'))
        self.assertTrue(AuditLog.objects.filter(action='commercial_rule_approve').exists())

    def test_conflict_blocks_approval_and_new_version_replaces(self):
        first = self.live(name='t1', rule_type='commission_rate', level='town', town=self.nellore, value=Decimal('8'))
        r = self.propose(self.boss, type='commission_rate', level='town', town_id=self.nellore.id, value='7')
        rid = r.data['id']
        self.act(self.boss, rid, 'submit')
        reg = signed_in('regional_admin', scope_all=True, email='second@univerin.in')
        resp = self.act(reg, rid, 'approve')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Conflicts', resp.data['error'])
        # A new version of the same rule replaces it instead.
        r = self.propose(self.boss, replaces=first.id, value='7')
        self.assertEqual(r.status_code, 201)
        nv = CommercialRule.objects.get(id=r.data['id'])
        self.assertEqual(nv.version, 3)
        self.act(self.boss, nv.id, 'submit')
        # Emergency override lets the Super Admin approve his own commission change.
        self.boss.put(API + 'settings/commercial-self-approval/', {'allowed': True}, format='json', HTTP_X_ADMIN_CSRF=csrf(self.boss))
        self.assertEqual(self.act(self.boss, nv.id, 'approve').status_code, 200)
        first.refresh_from_db()
        self.assertIsNotNone(first.ends_at)
        self.assertEqual(apply_rules(PricingRules(), self.biryani)[0].commission_rate, Decimal('7'))

    def test_regional_admin_proposes_only_in_area_and_cannot_approve(self):
        reg = signed_in('regional_admin', email='reg@univerin.in')
        from .models import AdminAccount
        acc = AdminAccount.objects.get(email='reg@univerin.in')
        acc.scope_regions = [self.region.id]
        acc.save()
        self.assertEqual(self.propose(reg, type='mov', level='global', value='300').status_code, 403)
        self.assertEqual(self.propose(reg, type='mov', level='town', town_id=self.ongole.id, value='300').status_code, 403)
        r = self.propose(reg, type='mov', level='town', town_id=self.kavali.id, value='300')
        self.assertEqual(r.status_code, 201)
        self.act(reg, r.data['id'], 'submit')
        self.assertEqual(self.act(reg, r.data['id'], 'approve').status_code, 403)
        self.assertEqual(self.act(self.boss, r.data['id'], 'approve').status_code, 200)

    def test_value_limits(self):
        self.assertEqual(self.propose(self.boss, type='commission_rate', level='global', value='75').status_code, 400)

    def test_simulation_numbers(self):
        buyer = User.objects.create(full_name='B', phone_number='9800000009', user_type='buyer')
        for amt in ('1000', '500'):
            Order.objects.create(buyer=buyer, vendor=self.biryani, total_amount=Decimal(amt), subtotal=Decimal(amt),
                                 status='delivered', delivery_address='x', payment_mode='cod')
        r = self.propose(self.boss, type='commission_rate', level='restaurant', vendor_id=str(self.biryani.id), value='12')
        sim = self.boss.get(API + f"commercial/rules/{r.data['id']}/simulate/").data
        self.assertEqual(sim['orders'], 2)
        self.assertEqual(sim['existing'], '10')
        self.assertEqual(sim['univerin'], '30.00')        # 1500 x 2%
        self.assertEqual(sim['restaurants'], '-35.40')    # incl. 18% GST


class OrderKeepsRuleRateTests(TestCase):
    def test_commission_rate_comes_from_applied_rule(self):
        from billing.checkout import commission_rate
        billing = {'applied_rules': [{'rule_id': 4, 'type': 'commission_rate', 'level': 'town', 'version': 2, 'value': '8.000'}]}
        self.assertEqual(commission_rate(None, billing), Decimal('8.000'))
        self.assertEqual(commission_rate(None, {}), PricingRules().commission_rate)


@override_settings(DEBUG=False)
class NonCommissionRulesTests(TestCase):
    def test_super_admin_approves_own_mov_rule(self):
        boss = signed_in('super_admin', scope_all=True)
        r = boss.post(API + 'commercial/rules/', {'type': 'mov', 'level': 'global', 'value': '300', 'change_reason': 'Festival'},
                      format='json', HTTP_X_ADMIN_CSRF=csrf(boss))
        rid = r.data['id']
        boss.post(API + f'commercial/rules/{rid}/submit/', {}, format='json', HTTP_X_ADMIN_CSRF=csrf(boss))
        r = boss.post(API + f'commercial/rules/{rid}/approve/', {'reason': 'Festival week'}, format='json', HTTP_X_ADMIN_CSRF=csrf(boss))
        self.assertEqual(r.status_code, 200)
