"""Buyer rewards, part 1."""
import uuid
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from adminpanel.models import AuditLog, Town
from adminpanel.test_dashboard import API, signed_in
from billing.models import OrderPricingBreakdown
from orders.models import Notification, Order, Refund
from users.models import User
from vendors.models import Product, Vendor

from . import rewards
from .models import BuyerReward, RewardEvent, RewardOccasion, RewardTown

ON = dict(BILLING_V2_ENABLED=True, BUYER_REWARDS_ENABLED=True, COD_ENABLED=True, DEBUG=False)


@override_settings(**ON)
class RewardTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9000000601', user_type='buyer')
        self.shop = self.make_shop('9000000602', 'A shop', 'A')
        self.shop_b = self.make_shop('9000000603', 'B shop', 'B')
        self.meal = Product.objects.create(vendor=self.shop, name='Meal', price=D('300'), gst_percentage=D('5'), category='Meals',
                                           gst_pricing_mode='exclusive')
        self.town = RewardTown.objects.create(town='Rajampet', is_on=True, on_since=timezone.now() - timedelta(days=200), monthly_budget=D('1000'))
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def make_shop(self, phone, name, model):
        owner = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=owner, shop_name=name, category='restaurant', phone_number='9', address='x', town='Rajampet',
                                     status='approved', bank_account_number='1234567890', bank_ifsc_code='TEST0001234',
                                     latitude=17.3850, longitude=78.4867, pricing_model=model)

    def deliver(self, shop=None, buyer=None, days_ago=0, model=None, food=D('375'), **kw):
        """A delivered order, through the same save() that the delivery partner's OTP uses."""
        shop = shop or self.shop
        o = Order.objects.create(buyer=buyer or self.buyer, vendor=shop, total_amount=D('400'), delivery_address='x',
                                 **{'payment_mode': 'online', 'payment_status': 'paid', **kw})
        OrderPricingBreakdown.objects.create(order=o, rules_version='t', engine_version='2', pricing_model=model or shop.pricing_model,
                                             food_value=food, food_taxable_value=food, restaurant_gst=D('0'), distance_km=D('1'),
                                             **self.zero())
        o.delivered_at = timezone.now() - timedelta(days=days_ago) if days_ago else None
        o.status = 'delivered'
        with patch('orders.views.send_expo_push_notification', create=True), self.captureOnCommitCallbacks(execute=True):
            o.save()
        if days_ago:
            rewards.on_delivered(o.pk)
        return o

    def zero(self):
        from django.db import models
        given = {'food_value', 'food_taxable_value', 'restaurant_gst', 'distance_km'}
        return {f.name: D('0') for f in OrderPricingBreakdown._meta.fields
                if isinstance(f, models.DecimalField) and f.name not in given and not f.has_default()}

    def got(self, buyer=None, **kw):
        return sorted((r.kind, r.milestone, int(r.amount)) for r in BuyerReward.objects.filter(buyer=buyer or self.buyer, **kw))

    def quote(self, code='auto', price=None):
        if price:
            Product.objects.filter(pk=self.meal.pk).update(price=D(price))
        return self.client.post('/api/billing/quote/', {
            'vendor_id': str(self.shop.pk), 'delivery_latitude': 17.412, 'delivery_longitude': 78.4867, 'coupon_code': code,
            'items': [{'product_id': str(self.meal.pk), 'quantity': 1}]}, format='json').data

    def place(self, code):
        with patch('orders.views.create_notification'):
            r = self.client.post('/api/orders/place/', {
                'vendor_id': str(self.shop.pk), 'client_request_id': str(uuid.uuid4()), 'delivery_address': 'A', 'payment_mode': 'cod',
                'delivery_latitude': 17.412, 'delivery_longitude': 78.4867, 'coupon_code': code,
                'items': [{'product_id': str(self.meal.pk), 'quantity': 1}]}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        return Order.objects.filter(buyer=self.buyer).latest('created_at')

    # ── Earning ──
    def test_first_and_milestones_once_each_in_a_cycle(self):
        for n in range(1, 13):
            self.deliver()
            want = [('first', 0, 15)] + [('repeat', m, a) for m, a in ((3, 15), (5, 20), (10, 30)) if n >= m]
            self.assertEqual(self.got(), sorted(want), n)
        self.assertEqual(RewardEvent.objects.filter(kind='issued').count(), 4)
        self.assertEqual(Notification.objects.filter(user=self.buyer, type='reward').count(), 4)

    def test_same_delivery_again_gives_nothing(self):
        o = self.deliver()
        self.assertEqual(rewards.on_delivered(o.pk), [])
        rewards.sweep()
        self.assertEqual((self.got(), RewardOccasion.objects.count()), ([('first', 0, 15)], 1))

    def test_a_new_cycle_starts_after_60_days(self):
        for d in (70, 69, 68):
            self.deliver(days_ago=d)
        self.assertEqual(self.got(), [('first', 0, 15), ('repeat', 3, 15)])
        self.deliver(); self.deliver()
        self.assertEqual(len(self.got()), 2)
        self.deliver()
        self.assertEqual(self.got(), [('first', 0, 15), ('repeat', 3, 15), ('repeat', 3, 15)])

    def test_model_b_unpaid_own_shop_and_old_customer(self):
        self.deliver(self.shop_b)
        self.deliver(payment_status='pending')
        self.assertEqual(RewardOccasion.objects.count(), 0)
        self.deliver(buyer=self.shop.user)
        self.assertEqual(RewardOccasion.objects.count(), 0)
        self.deliver()                       # counts, but it is not this buyer's first order on UNIVERIN
        # 30 Dec 2026: the first (Model B) order already gave the first-order reward; it still counts for nothing else.
        self.assertEqual((self.got(), RewardOccasion.objects.count()), ([('first', 0, 15)], 1))

    def test_multi_shop_payment_counts_once(self):
        from orders.models import MultiShopCheckout
        other = self.make_shop('9000000604', 'A2', 'A')
        with patch.object(rewards, '_key', lambda o: 'multi:1'):
            self.deliver(); self.deliver(other)
        self.assertEqual(RewardOccasion.objects.count(), 1)
        o = Order(multi_checkout_id=uuid.uuid4()) if MultiShopCheckout._meta.pk.get_internal_type() == 'UUIDField' else Order(multi_checkout_id=5)
        self.assertEqual(rewards._key(o), f'multi:{o.multi_checkout_id}')

    def test_budget_stops_new_rewards_and_keeps_given_ones(self):
        RewardTown.objects.update(monthly_budget=D('20'))
        self.deliver(); self.deliver(); self.deliver()
        self.assertEqual(self.got(), [('first', 0, 15)])          # ₹15 for 3 orders does not fit in the ₹5 left
        self.assertEqual(D(self.quote()['coupon']['discount']), D('15'))
        RewardTown.objects.update(monthly_budget=D('500'))
        self.deliver()
        self.assertEqual(self.got(), [('first', 0, 15), ('repeat', 3, 15)])

    def test_town_off_switch_off_and_test_phone(self):
        RewardTown.objects.update(is_on=False)
        self.deliver()
        RewardTown.objects.update(is_on=True)
        with self.settings(BUYER_REWARDS_ENABLED=False):
            self.deliver()
            self.assertEqual(self.client.get('/api/offers/rewards/?town=Rajampet').data, {'enabled': False})
            self.assertEqual(RewardOccasion.objects.count(), 0)
            with self.settings(BUYER_REWARDS_TEST_PHONES=('9000000601',)):
                self.deliver()
        self.assertEqual(RewardOccasion.objects.count(), 1)

    def test_worker_finds_a_missed_delivery(self):
        with patch.object(rewards, 'on_delivered', side_effect=RuntimeError('down')):
            self.deliver()                                         # the delivery itself still works
        self.assertEqual(self.got(), [])
        rewards.sweep()
        self.assertEqual(self.got(), [('first', 0, 15)])

    # ── Refunds and expiry ──
    def test_full_refund_takes_back_unused_and_part_refund_does_not(self):
        orders = [self.deliver() for _ in range(3)]
        r = Refund.objects.create(order=orders[2], requested_by=self.buyer, reason='x', status='approved', amount_paise=10000)
        rewards.sweep()
        self.assertEqual(len(self.got(status='active')), 2)
        r.amount_paise = 40000; r.save()
        rewards.sweep(); rewards.sweep()
        self.assertEqual(self.got(status='active'), [('first', 0, 15)])
        self.deliver()                                             # the third good order earns it again
        self.assertEqual(self.got(status='active'), [('first', 0, 15), ('repeat', 3, 15)])

    def test_expired_money_goes_back_to_the_budget(self):
        self.deliver()
        self.assertEqual(rewards.budget(self.town)['left'], D('985'))
        BuyerReward.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertIsNone(self.quote()['coupon'])
        rewards.sweep()
        self.assertEqual((self.got(status='expired'), rewards.budget(self.town)['left']), ([('first', 0, 15)], D('1000')))

    # ── Using ──
    def test_only_the_buyer_total_and_univerin_income_change(self):
        self.deliver()
        off, q = self.quote('')['breakdown'], self.quote()
        on = q['breakdown']
        self.assertTrue(q['coupon']['reward'])
        self.assertEqual({k for k in off if off[k] != on[k]}, {'univerin_discount', 'customer_total', 'univerin_revenue', 'coupon'})
        self.assertEqual(D(off['customer_total']) - D(on['customer_total']), D('15'))
        self.assertEqual([c['reward'] for c in q['available_coupons']], [True])

    def test_minimum_other_buyer_and_model_b(self):
        self.deliver()
        code = BuyerReward.objects.get().code
        self.assertIsNone(self.quote(price='150')['coupon'])       # buyer price 187.50
        self.assertIn('at least ₹199', self.quote(code)['coupon_error'])
        self.assertIsNotNone(self.quote(code, price='160')['coupon'])     # buyer price 200
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='B')
        self.assertIsNotNone(self.quote(code, price='300')['coupon'])     # 30 Dec 2026: the first-order reward works at Model B too
        BuyerReward.objects.update(kind='repeat', milestone=3)
        self.assertIn('cannot be used at this restaurant', self.quote(code, price='300')['coupon_error'])   # other rewards: Model A only
        other = APIClient(); other.force_authenticate(User.objects.create(full_name='C', phone_number='9000000699', user_type='buyer'))
        self.client = other
        self.assertIsNone(self.quote(code)['coupon'])

    def test_used_once_given_back_on_cancel(self):
        self.deliver()
        r = BuyerReward.objects.get()
        o = self.place(r.code)
        r.refresh_from_db()
        self.assertEqual((r.status, r.used_order_id), ('used', o.pk))
        self.assertIn('already used', self.quote(r.code)['coupon_error'])
        self.assertEqual(rewards.budget(self.town)['used'], D('15'))
        o.status = 'cancelled'; o.save()
        r.refresh_from_db()
        self.assertEqual((r.status, r.used_order_id), ('active', None))
        self.assertEqual(list(r.events.values_list('kind', flat=True)), ['issued', 'used', 'returned'])

    def test_two_payments_at_the_same_time_are_both_in_the_budget(self):
        self.deliver()
        r = BuyerReward.objects.get()
        a, b = self.deliver(), self.deliver(days_ago=1)
        for o in (a, b, b):
            rewards.record_for_order(o, {'id': str(r.pk)})
        self.assertEqual(rewards.budget(self.town)['used'], D('30'))

    def test_bigger_offer_wins_and_the_ledger_cannot_change(self):
        from .models import UniverinOffer
        self.deliver()
        now = timezone.now()
        UniverinOffer.objects.create(name='O', code='UNI15', discount_type='flat', discount_value=D('15'), budget=D('1000'),
                                     starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5))
        self.assertEqual(self.quote()['coupon']['code'], 'UNI15')         # same amount: the reward is kept for later
        with self.assertRaises(ValueError):
            RewardEvent.objects.first().save()

    def test_buyer_page(self):
        d = self.client.get('/api/offers/rewards/?town=rajampet').data
        self.assertEqual((d['enabled'], d['progress']['done'], d['ready']), (True, 0, []))
        for _ in range(3):
            self.deliver()
        d = self.client.get('/api/offers/rewards/?town=Rajampet').data
        self.assertEqual((d['progress']['done'], [s['got'] for s in d['progress']['steps']], len(d['ready'])), (3, [True, False, False], 2))
        self.assertFalse(d['progress']['budget_over'])
        self.assertEqual(len(self.client.get('/api/offers/rewards/?town=Kodur').data['ready']), 2)

    # ── Admin ──
    def test_admin(self):
        Town.objects.get_or_create(name='Rajampet')
        RewardTown.objects.all().delete()
        boss, town = signed_in('super_admin', scope_all=True), signed_in('town_admin', towns=['Rajampet'], email='t@univerin.in')
        for c in (boss, town):
            c.credentials(HTTP_X_ADMIN_CSRF=c.get(API + 'auth/me/').data['csrf'])
        body = {'town': 'Rajampet', 'on': True, 'reason': 'Launch in Rajampet'}
        self.assertEqual(town.post(API + 'rewards/town/', {**body, 'budget': 500}, format='json').status_code, 403)
        self.assertEqual(boss.post(API + 'rewards/town/', body, format='json').status_code, 400)       # no budget yet
        r = boss.post(API + 'rewards/town/', {**body, 'budget': 500}, format='json')
        self.assertEqual((r.status_code, r.data['town']['on']), (200, True), r.data)
        self.deliver()
        d = town.get(API + 'rewards/').data
        self.assertEqual((d['can_change'], d['recent'][0]['amount'], d['plan']['milestones'][0]), (False, '15.00', {'at': 3, 'amount': '15'}))
        plan = {'first_amount': 25, 'min_order': 249, 'valid_days': 20, 'cycle_days': 60, 'milestones': [{'at': 2, 'amount': 10}], 'reason': 'Try more'}
        self.assertEqual(boss.post(API + 'rewards/plan/', {**plan, 'min_order': 20}, format='json').status_code, 400)
        self.assertEqual(town.post(API + 'rewards/plan/', plan, format='json').status_code, 403)
        self.assertEqual(boss.post(API + 'rewards/plan/', plan, format='json').status_code, 200)
        self.deliver(); self.deliver()
        self.assertEqual(self.got(), [('first', 0, 15), ('repeat', 3, 15)])       # a started cycle keeps its promise
        self.assertEqual(AuditLog.objects.filter(action__startswith='reward_').count(), 2)

    def test_budget_alert(self):
        from adminpanel.alerts import find_problems
        RewardTown.objects.update(monthly_budget=D('16'))
        self.deliver()
        self.assertEqual([p['title'] for p in find_problems().values() if p['kind'] == 'reward_budget'], ['Buyer rewards in Rajampet: 90% of the budget is used'])


@override_settings(**ON, BUYER_REWARDS_PART2_ENABLED=True)
class RewardPart2Tests(RewardTests):
    """Bigger orders, Silver and Gold. The helpers are shared; the part 1 tests run only once, above."""

    def amounts(self, *kinds):
        return sorted((r.kind, int(r.amount)) for r in BuyerReward.objects.filter(buyer=self.buyer, kind__in=kinds).exclude(status='reversed'))

    def test_part2_is_off_by_itself(self):
        with self.settings(BUYER_REWARDS_PART2_ENABLED=False):
            for _ in range(6):
                self.deliver(food=D('800'))
            rewards.sweep()
            self.assertEqual(self.amounts('order', 'silver', 'gold'), [])
            self.assertNotIn('level', self.client.get('/api/offers/rewards/?town=Rajampet').data['progress'])

    def test_order_value_limits(self):
        for food, want in (('349.99', 0), ('350', 5), ('499.99', 5), ('500', 10), ('749.99', 10), ('750', 15), ('3000', 15)):
            BuyerReward.objects.all().delete()
            o = self.deliver(food=D(food))
            self.assertEqual(sum(a for _, a in self.amounts('order')), want, food)
            rewards.on_delivered(o.pk); rewards.sweep()
            self.assertLessEqual(len(self.amounts('order')), 1)

    def test_multi_shop_each_shop_alone_and_15_in_all(self):
        with patch.object(rewards, '_key', lambda o: 'multi:1'):
            for food in ('180', '120', '80'):
                self.deliver(food=D(food))
            self.assertEqual(self.amounts('order'), [])                # ₹380 together does not count
            for food in ('500', '500', '900'):
                self.deliver(food=D(food))
        self.assertEqual(self.amounts('order'), [('order', 5), ('order', 10)])
        self.assertEqual(RewardOccasion.objects.count(), 1)

    def test_silver_then_gold_once_a_month(self):
        for n in range(1, 13):
            self.deliver(food=D('100'))
            self.assertEqual(self.amounts('silver', 'gold'), [('silver', 10)] if n >= 5 else [], n)
        rewards.sweep(); rewards.sweep()
        self.assertEqual(self.amounts('silver', 'gold'), [('silver', 10)])
        later = (timezone.localtime().replace(day=1) + timedelta(days=32)).replace(day=2)
        rewards.sweep(later); rewards.sweep(later)                    # next month, without a new order
        self.assertEqual(self.amounts('silver', 'gold'), [('gold', 20), ('silver', 10)])
        rewards.sweep(timezone.now() + timedelta(days=120))           # the 90 days are over
        self.assertEqual(len(self.amounts('silver', 'gold')), 2)

    def test_refund_takes_back_its_own_reward(self):
        orders = [self.deliver(food=D('500')) for _ in range(5)]
        self.assertEqual(len(self.amounts('order')), 5)
        self.assertEqual(self.amounts('silver'), [('silver', 10)])
        Refund.objects.create(order=orders[4], requested_by=self.buyer, reason='x', status='approved', amount_paise=40000)
        rewards.sweep()
        self.assertEqual((len(self.amounts('order')), self.amounts('silver')), (4, []))
        self.deliver(food=D('100'))
        self.assertEqual(self.amounts('silver'), [('silver', 10)])

    def test_buyer_page_and_checkout(self):
        for _ in range(5):
            self.deliver(food=D('350'))
        d = self.client.get('/api/offers/rewards/?town=Rajampet').data['progress']
        self.assertEqual((d['level']['name'], d['level']['count'], d['order_steps'][0]), ('silver', 5, {'min': 350, 'amount': '5'}))
        self.assertEqual(D(self.quote()['coupon']['discount']), D('20'))       # the biggest one first
        code = BuyerReward.objects.filter(kind='order').first().code
        self.assertEqual(self.quote(code)['coupon']['name'], 'Bigger order reward')

    def test_admin_changes_part_2(self):
        boss = signed_in('super_admin', scope_all=True)
        boss.credentials(HTTP_X_ADMIN_CSRF=boss.get(API + 'auth/me/').data['csrf'])
        plan = {**boss.get(API + 'rewards/').data['plan'], 'reason': 'Less for launch'}
        post = lambda **kw: boss.post(API + 'rewards/plan/', {**plan, **kw}, format='json').status_code
        self.assertEqual(post(gold_at=5), 400)
        self.assertEqual(post(order_steps=[{'min': 500, 'amount': 10}, {'min': 400, 'amount': 15}]), 400)
        self.assertEqual(post(order_steps=[], silver_amount=0, gold_amount=0), 200)
        for _ in range(5):
            self.deliver(food=D('800'))
        self.assertEqual(self.amounts('order', 'silver', 'gold'), [])


# Keep only part 2's own tests in the second class.
for _name in [n for n in vars(RewardTests) if n.startswith('test_') and n not in vars(RewardPart2Tests)]:
    setattr(RewardPart2Tests, _name, None)


@override_settings(**ON, BUYER_REWARDS_PART3_ENABLED=True)
class InviteTests(RewardTests):
    """Invite a friend. The part 1 tests are not run again here."""

    def setUp(self):
        super().setUp()
        self.friend = User.objects.create(full_name='Friend', phone_number='9000000611', user_type='buyer')
        self.code = self.page()['code']

    def as_user(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def page(self, user=None):
        return self.as_user(user or self.buyer).get('/api/offers/rewards/?town=Rajampet').data['invite']

    def enter(self, user=None, code=None):
        return self.as_user(user or self.friend).post('/api/offers/rewards/friend-code/', {'code': code or self.code}, format='json')

    def invites(self, user=None):
        return [(k, a) for k, _, a in self.got(user) if k.startswith('invite')]

    def test_invite_shows_even_when_the_town_has_no_rewards(self):
        d = self.as_user(self.buyer).get('/api/offers/rewards/?town=Nowhere').data
        self.assertTrue(d['enabled'])
        self.assertIsNone(d['progress'])
        self.assertEqual(d['invite']['code'], self.code)

    def test_both_get_25_once_after_the_friends_order(self):
        self.assertEqual(self.page()['code'], self.code)                       # the code stays the same
        self.assertEqual(self.enter(code=f' {self.code.lower()} ').status_code, 200)
        self.assertEqual((self.page()['joined'], self.invites()), (1, []))
        self.deliver(buyer=self.friend, food=D('198.99'))
        self.assertEqual(self.invites(self.friend), [])
        o = self.deliver(buyer=self.friend, food=D('199'))
        self.assertEqual((self.invites(self.friend), self.invites()), ([('invited', 25)], [('invite', 25)]))
        rewards.on_delivered(o.pk); rewards.sweep(); self.deliver(buyer=self.friend)
        self.assertEqual(BuyerReward.objects.filter(invite__isnull=False).count(), 2)
        self.assertEqual(self.page()['rewarded'], 1)
        self.assertEqual(D(self.quote()['coupon']['discount']), D('25'))       # the inviter can use it

    def test_first_order_reward_from_any_restaurant(self):
        from orders.models import Refund
        o = self.deliver(shop=self.shop_b)
        self.assertEqual([k for k, _, _ in self.got()], ['first'])
        self.deliver(shop=self.shop_b)
        rewards.on_delivered(o.pk); rewards.sweep()
        self.assertEqual([k for k, _, _ in self.got()], ['first'])            # once, and the 2nd order counts for nothing
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='B')
        self.assertIsNotNone(self.quote(price='300')['coupon'])             # usable at a Model B shop
        Refund.objects.create(order=o, requested_by=self.buyer, reason='x', status='approved')
        rewards.sweep()
        # The refunded order no longer counts, so the 2nd order becomes the first and earns it (same as Model A).
        self.assertEqual(sorted(BuyerReward.objects.filter(kind='first').values_list('status', flat=True)), ['active', 'reversed'])

    def test_any_restaurant_earns_and_uses_the_invite(self):
        # Founder, 30 Dec 2026: the referral is the same for every restaurant, Model A or B.
        from orders.models import Refund
        self.assertEqual(self.enter().status_code, 200)
        o = self.deliver(shop=self.shop_b, buyer=self.friend, food=D('199'))
        self.assertEqual((self.invites(self.friend), self.invites()), ([('invited', 25)], [('invite', 25)]))
        self.assertEqual([k for k, _, _ in self.got(self.friend, kind='first')], ['first'])   # plus the first-order reward
        rewards.on_delivered(o.pk); rewards.sweep()
        self.assertEqual(BuyerReward.objects.filter(invite__isnull=False).count(), 2)
        Vendor.objects.filter(pk=self.shop.pk).update(pricing_model='B')
        self.assertEqual(D(self.quote()['coupon']['discount']), D('25'))       # usable at a Model B shop too
        Refund.objects.create(order=o, requested_by=self.friend, reason='x', status='approved')
        rewards.sweep()
        self.assertEqual(sorted(BuyerReward.objects.filter(invite__isnull=False).values_list('status', flat=True)), ['reversed', 'reversed'])

    def test_wrong_codes(self):
        reason = lambda r: r.data.get('reason')
        self.assertEqual(reason(self.enter(code='NOPE123')), 'wrong')
        self.assertEqual(reason(self.enter(self.buyer)), 'own')
        self.assertEqual(self.enter().status_code, 200)
        self.assertEqual(reason(self.enter()), 'already')
        self.assertEqual(reason(self.enter(self.buyer, self.page(self.friend)['code'])), 'circle')
        old = User.objects.create(full_name='Old', phone_number='9000000612', user_type='buyer')
        self.deliver(self.shop_b, buyer=old)
        self.assertEqual(reason(self.enter(old)), 'not_new')
        self.assertFalse(self.page(old)['can_enter'])

    def test_off_by_itself(self):
        with self.settings(BUYER_REWARDS_PART3_ENABLED=False):
            self.assertIsNone(self.page())
            self.assertEqual(self.enter().data['reason'], 'off')
        self.enter()
        with self.settings(BUYER_REWARDS_PART3_ENABLED=False):
            self.deliver(buyer=self.friend); rewards.sweep()
        self.assertEqual(self.invites(), [])

    def test_same_place_is_checked_by_an_admin(self):
        here = dict(delivery_latitude=17.412, delivery_longitude=78.4867)
        self.deliver(**here)
        self.enter()
        self.deliver(buyer=self.friend, **here)
        self.assertEqual(self.invites(), [])
        boss = signed_in('super_admin', scope_all=True)
        boss.credentials(HTTP_X_ADMIN_CSRF=boss.get(API + 'auth/me/').data['csrf'])
        row = boss.get(API + 'rewards/').data['invites'][0]
        self.assertEqual(row['status'], 'check')
        from adminpanel.alerts import find_problems
        self.assertTrue(any(k.startswith('invite:') for k in find_problems()))
        url = f"{API}rewards/invites/{row['id']}/"
        self.assertEqual(boss.post(url + 'approve/', {}, format='json').status_code, 400)
        self.assertEqual(boss.post(url + 'approve/', {'reason': 'Same family'}, format='json').status_code, 200)
        self.assertEqual((self.invites(), self.invites(self.friend)), ([('invite', 25)], [('invited', 25)]))
        self.assertEqual(boss.post(url + 'reject/', {'reason': 'Too late'}, format='json').status_code, 409)

    def test_budget_both_or_none_and_later(self):
        RewardTown.objects.update(monthly_budget=D('60'))
        self.enter()
        self.deliver(buyer=self.friend)                              # ₹15 first order leaves ₹45, not enough for ₹50
        self.assertEqual(self.invites() + self.invites(self.friend), [])
        RewardTown.objects.update(monthly_budget=D('500'))
        rewards.sweep(); rewards.sweep()
        self.assertEqual((self.invites(), self.invites(self.friend)), ([('invite', 25)], [('invited', 25)]))

    def test_month_limit_of_friends(self):
        from .models import RewardPlan
        RewardPlan.objects.create(milestones=[{'at': 3, 'amount': '20'}], invite_month_max=1)
        self.enter(); self.deliver(buyer=self.friend)
        second = User.objects.create(full_name='S', phone_number='9000000613', user_type='buyer')
        self.enter(second); self.deliver(buyer=second)
        self.assertEqual(len(self.invites()), 1)
        rewards.sweep(rewards.month_start() + timedelta(days=32))
        self.assertEqual(len(self.invites()), 2)

    def test_full_refund(self):
        self.enter()
        o = self.deliver(buyer=self.friend)
        Refund.objects.create(order=o, requested_by=self.friend, reason='x', status='approved', amount_paise=40000)
        rewards.sweep(); rewards.sweep()
        self.assertEqual(BuyerReward.objects.filter(invite__isnull=False, status='reversed').count(), 2)
        self.deliver(buyer=self.friend)
        self.assertEqual(self.got(status='active'), [])


    # ── Birthday ──
    def birthday(self, d, user=None):
        return self.as_user(user or self.buyer).post('/api/offers/rewards/birthday/', {'day': d.day, 'month': d.month}, format='json')

    def test_birthday_reward_once_a_year(self):
        day = timezone.localdate() + timedelta(days=20)
        self.assertEqual(self.as_user(self.buyer).post('/api/offers/rewards/birthday/', {'day': 31, 'month': 2}, format='json').status_code, 400)
        self.deliver()
        self.assertEqual((self.birthday(day).status_code, self.birthday(day).status_code), (200, 400))       # saved once
        self.birthday(day, self.friend)                                    # the friend has no order yet
        noon = timezone.now() + timedelta(days=20)
        rewards.sweep(noon - timedelta(days=1))
        self.assertFalse(BuyerReward.objects.filter(kind='birthday').exists())
        RewardTown.objects.update(monthly_budget=D('1000'))
        rewards.sweep(noon); rewards.sweep(noon); rewards.sweep(noon + timedelta(days=1))
        r = BuyerReward.objects.get(kind='birthday')
        self.assertEqual((r.buyer, r.amount, r.min_order, (r.expires_at - r.issued_at).days), (self.buyer, D('50'), D('499'), 7))

    def test_birthday_saved_too_late_waits_a_year(self):
        self.deliver()
        day = timezone.localdate() + timedelta(days=3)
        self.birthday(day)
        rewards.sweep(timezone.now() + timedelta(days=3))
        self.assertFalse(BuyerReward.objects.filter(kind='birthday').exists())

    def test_birthday_29_february(self):
        from datetime import datetime
        from .models import Birthday
        self.deliver()
        Birthday.objects.create(buyer=self.buyer, day=29, month=2)
        Birthday.objects.update(created_at=timezone.make_aware(datetime(2026, 1, 1)))
        rewards.sweep(timezone.make_aware(datetime(2027, 2, 27, 12)))
        self.assertFalse(BuyerReward.objects.filter(kind='birthday').exists())
        rewards.sweep(timezone.make_aware(datetime(2027, 2, 28, 12)))
        self.assertEqual(BuyerReward.objects.filter(kind='birthday').count(), 1)


for _name in [n for n in vars(RewardTests) if n.startswith('test_') and n not in vars(InviteTests)]:
    setattr(InviteTests, _name, None)
