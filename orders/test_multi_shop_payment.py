"""Multi-shop cart, step 2: one payment, one order per shop, and refunds of one shop's part."""
import hashlib
import hmac
import math
import os
import threading
import uuid
from datetime import timedelta
from decimal import Decimal as D
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from orders import multi_shop_payment
from orders.auto_cancel import cancel_unaccepted_orders
from orders.models import MultiShopCheckout, Notification, Order, Refund
from orders.refund_service import RefundError, process_reserved_refund, transition_order_with_refund
from users.models import User
from vendors.models import Product, Vendor

LAT, LNG = 17.3850, 78.4867
KM = 360 / (2 * math.pi * 6371)
BASE = '/api/orders/payment/multi/'


class FakeRazorpay:
    """Only what our code uses, with the same money rules as Razorpay."""
    def __init__(self):
        self.orders, self.payments, self.refunds = {}, {}, []
        self.order = self.payment = self
        self.down = False

    # client.order.create / fetch / payments and client.payment.fetch / refund
    def create(self, data):
        if self.down:
            raise ConnectionError('down')
        oid = f'order_m{len(self.orders) + 1}'
        self.orders[oid] = dict(data, id=oid)
        return self.orders[oid]

    def fetch(self, key):
        if self.down:
            raise ConnectionError('down')
        return dict(self.orders.get(key) or self.payments[key])

    def pay(self, oid, status='captured', **extra):
        pid = f'pay_m{len(self.payments) + 1}'
        self.payments[pid] = dict(id=pid, order_id=oid, amount=self.orders[oid]['amount'], currency='INR', status=status,
                                  captured=status == 'captured', amount_refunded=0, **extra)
        return pid

    def order_payments(self, oid):
        if self.down:
            raise ConnectionError('down')
        items = [p for p in self.payments.values() if p['order_id'] == oid]
        return {'count': len(items), 'items': items}

    def refund(self, pid, data):
        pay = self.payments[pid]
        assert pay['amount_refunded'] + data['amount'] <= pay['amount'], 'Razorpay refuses this'
        pay['amount_refunded'] += data['amount']
        self.refunds.append(data['amount'])
        return {'id': f'rfnd_{len(self.refunds)}', 'payment_id': pid, 'amount': data['amount'], 'currency': 'INR',
                'status': 'processed'}


# `payments` is a method on client.order but a dict in the fake, so expose it here.
class Client:
    def __init__(self, fake):
        self.payment = fake
        self.order = type('O', (), {'create': staticmethod(fake.create), 'fetch': staticmethod(fake.fetch),
                                    'payments': staticmethod(fake.order_payments)})


class Setup:
    def setUp(self):
        self.rzp = FakeRazorpay()
        for p in (patch('orders.payment_views.get_razorpay_client', lambda: Client(self.rzp)),
                  patch.dict(os.environ, {'RAZORPAY_KEY_SECRET': 'test-only'}),
                  override_settings(BILLING_V2_ENABLED=True, MULTI_SHOP_CART_ENABLED=True, MULTI_SHOP_MAX_SHOPS=3,
                                    RAZORPAY_AUTO_REFUNDS_ENABLED=True)):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        self.buyer = User.objects.create(full_name='B', phone_number='9000000701', user_type='buyer')
        self.client = self.login(self.buyer)
        self.phone = 9000000710
        self.shops = [self.shop('Restaurant', 1.5, '180'), self.shop('Bakery', 3, '120'), self.shop('Juice', 5, '80')]

    def login(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def shop(self, name, km, price, model='B'):
        self.phone += 1
        owner = User.objects.create(full_name=name, phone_number=str(self.phone), user_type='vendor')
        v = Vendor.objects.create(
            user=owner, shop_name=name, category='restaurant', phone_number='9', address='x', town='T', status='approved',
            bank_account_number='1234567890', bank_ifsc_code='TEST0001234', latitude=LAT + km * KM, longitude=LNG,
            pricing_model=model)
        v.item = Product.objects.create(vendor=v, name=name + ' item', price=D(price), gst_percentage=D('5'),
                                        gst_pricing_mode='exclusive')
        return v

    def body(self, amount=50720, **kw):
        return {'client_request_id': str(uuid.uuid4()), 'expected_amount_paise': amount, 'delivery_address': 'Home',
                'delivery_latitude': LAT, 'delivery_longitude': LNG,
                'shops': [{'vendor_id': str(s.pk), 'notes': f'note {s.shop_name}',
                           'items': [{'product_id': str(s.item.pk), 'quantity': 1}]} for s in self.shops], **kw}

    def create(self, body=None):
        return self.client.post(BASE + 'create/', body or self.body(), format='json')

    def confirm(self, oid, pid, client=None, signature=None):
        sign = signature or hmac.new(b'test-only', f'{oid}|{pid}'.encode(), hashlib.sha256).hexdigest()
        return (client or self.client).post(BASE + 'confirm/', {
            'razorpay_order_id': oid, 'razorpay_payment_id': pid, 'razorpay_signature': sign}, format='json')

    def recover(self, oid):
        return self.client.post(BASE + 'recover/', {'razorpay_order_id': oid}, format='json')

    def paid(self):
        """Pay for the cart; returns the orders as [restaurant, bakery, juice]."""
        oid = self.create().data['razorpay_order_id']
        with self.captureOnCommitCallbacks(execute=True) if hasattr(self, 'captureOnCommitCallbacks') else transaction.atomic():
            r = self.confirm(oid, self.rzp.pay(oid))
        self.assertEqual(r.status_code, 201, r.data)
        self.parent = MultiShopCheckout.objects.get(razorpay_order_id=oid)
        return [Order.objects.get(vendor=s) for s in self.shops]

    def send_refunds(self):
        with open(os.devnull, 'w') as quiet:
            call_command('process_order_refunds', execute=True, stdout=quiet, stderr=quiet)


class MultiPaymentTests(Setup, TestCase):
    # ── create ───────────────────────────────────────────────────────────────
    def test_create_makes_one_payment_and_no_orders(self):
        r = self.create()
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['amount'], 50720)
        self.assertEqual(len(self.rzp.orders), 1)
        self.assertFalse(Order.objects.exists())

    def test_same_tap_twice_gives_the_same_payment(self):
        body = self.body()
        a, b = self.create(body), self.create(body)
        self.assertEqual(a.data, b.data)
        self.assertEqual((len(self.rzp.orders), MultiShopCheckout.objects.count()), (1, 1))
        body['delivery_address'] = 'Other'
        self.assertEqual(self.create(body).status_code, 409)

    def test_razorpay_down_can_be_retried(self):
        body = self.body()
        self.rzp.down = True
        self.assertEqual(self.create(body).status_code, 503)
        self.rzp.down = False
        self.assertEqual(self.create(body).status_code, 200)
        self.assertEqual(MultiShopCheckout.objects.count(), 1)

    def test_a_change_must_be_agreed_again(self):
        Product.objects.filter(pk=self.shops[1].item.pk).update(price=D('130'))
        r = self.create()
        self.assertEqual((r.status_code, r.data['changed']), (409, True))
        new = r.data['quote']['amount_paise']
        self.assertNotEqual(new, 50720)
        Vendor.objects.filter(pk=self.shops[1].pk).update(is_open=False)
        r = self.create(self.body(new))
        self.assertEqual([s['problem'] for s in r.data['quote']['shops']], [None, 'closed', None])
        self.assertFalse(MultiShopCheckout.objects.exists() or self.rzp.orders)

    def test_create_is_refused_when_off_or_wrong(self):
        with override_settings(MULTI_SHOP_CART_ENABLED=False, MULTI_SHOP_TEST_PHONES=()):
            self.assertEqual(self.create().status_code, 403)
        for bad in (dict(client_request_id='x'), dict(expected_amount_paise=None), dict(delivery_address=' '), dict(shops=[])):
            self.assertEqual(self.create(self.body(**bad)).status_code, 400, bad)
        self.assertEqual(self.login(self.shops[0].user).post(BASE + 'create/', self.body(), format='json').status_code, 403)
        self.assertFalse(MultiShopCheckout.objects.exists())

    # ── confirm ──────────────────────────────────────────────────────────────
    def test_payment_creates_one_order_for_each_shop(self):
        orders = self.paid()
        self.assertEqual([o.total_amount for o in orders], [D('210.90'), D('158.10'), D('126.40')])
        self.assertEqual(sum(o.total_amount for o in orders) + D('11.80'), D('507.20'))
        for o, s in zip(orders, self.shops):
            self.assertEqual((o.status, o.payment_mode, o.payment_status), ('placed', 'online', 'paid'))
            self.assertEqual((o.platform_fee, o.gst_on_platform), (D('0'), D('0')))      # it is on the checkout
            self.assertEqual((o.instructions, o.delivery_address), (f'note {s.shop_name}', 'Home'))
            self.assertEqual([i.product_id for i in o.items.all()], [s.item.pk])
            self.assertEqual(o.pricing_breakdown.customer_total, o.total_amount)
        self.assertEqual([o.pricing_breakdown.restaurant_settlement for o in orders], [D('140.76'), D('93.84'), D('62.56')])
        # Each shop is told about its own order only.
        for o, s in zip(orders, self.shops):
            self.assertEqual([n.order_id for n in Notification.objects.filter(user=s.user, type='new_order')], [o.pk])

    def test_confirming_again_creates_nothing(self):
        self.paid()
        oid, pid = self.parent.razorpay_order_id, self.parent.razorpay_payment_id
        for r in (self.confirm(oid, pid), self.recover(oid), self.confirm(oid, pid)):
            self.assertEqual((r.status_code, len(r.data['orders'])), (200, 3))
        self.assertEqual(Order.objects.count(), 3)
        self.assertEqual(self.confirm(oid, 'pay_other').status_code, 409)

    def test_lost_network_is_recovered_even_when_switched_off(self):
        oid = self.create().data['razorpay_order_id']
        self.assertEqual(self.recover(oid).data['status'], 'unpaid')
        self.rzp.pay(oid, status='failed')
        waiting = self.rzp.pay(oid, status='authorized')
        self.assertEqual(self.recover(oid).data['status'], 'pending')
        self.assertFalse(Order.objects.exists())
        self.rzp.payments[waiting]['status'] = 'captured'
        with override_settings(MULTI_SHOP_CART_ENABLED=False):
            self.assertEqual(self.recover(oid).status_code, 201)
        self.assertEqual(Order.objects.count(), 3)

    def test_bad_payments_create_no_orders(self):
        oid = self.create().data['razorpay_order_id']
        pid = self.rzp.pay(oid, status='failed')
        self.assertEqual(self.confirm(oid, pid).status_code, 409)
        self.assertEqual(self.confirm(oid, pid, signature='bad').status_code, 400)
        pid = self.rzp.pay(oid)
        self.rzp.payments[pid]['amount'] = 100
        self.assertEqual(self.confirm(oid, pid).status_code, 409)
        self.rzp.payments[pid]['amount'] = 50720
        other = User.objects.create(full_name='X', phone_number='9000000799', user_type='buyer')
        self.assertEqual(self.confirm(oid, pid, client=self.login(other)).status_code, 404)
        self.rzp.down = True
        self.assertEqual(self.confirm(oid, pid).status_code, 503)
        self.assertFalse(Order.objects.exists())

    def test_orders_are_created_all_together_or_not_at_all(self):
        oid = self.create().data['razorpay_order_id']
        pid = self.rzp.pay(oid)
        real, calls = multi_shop_payment._create_shop_order, []

        def second_fails(*a):
            calls.append(1)
            if len(calls) == 2:
                raise IntegrityError('same order number')
            return real(*a)

        def second_breaks(*a):
            if Order.objects.exists():
                raise RuntimeError('broken')
            return real(*a)
        with patch.object(multi_shop_payment, '_create_shop_order', side_effect=second_breaks):
            self.assertEqual(self.confirm(oid, pid).status_code, 503)
        self.assertFalse(Order.objects.exists())                               # the first one is undone too
        with patch.object(multi_shop_payment, '_create_shop_order', side_effect=second_fails):
            self.assertEqual(self.confirm(oid, pid).status_code, 201)      # tried again by itself
        self.assertEqual(Order.objects.count(), 3)

    def test_a_normal_order_still_cannot_share_a_payment(self):
        make = lambda: Order.objects.create(buyer=self.buyer, vendor=self.shops[0], total_amount=1, delivery_address='A',
                                            razorpay_payment_id='pay_single')
        make()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make()

    # ── one shop cancels ─────────────────────────────────────────────────────
    def test_bakery_rejects_and_only_its_part_is_refunded(self):
        restaurant, bakery, juice = self.paid()
        r = self.login(self.shops[1].user).post(f'/api/orders/{bakery.pk}/status/', {'status': 'rejected'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.send_refunds()
        self.assertEqual(self.rzp.refunds, [15810])
        self.assertEqual(Refund.objects.get().processing_state, 'completed')
        for o in (restaurant, juice):
            o.refresh_from_db()
            self.assertEqual(o.status, 'placed')
        self.send_refunds()      # running again sends nothing more
        self.assertEqual(self.rzp.refunds, [15810])

    def test_last_cancelled_shop_also_returns_the_platform_fee(self):
        orders = self.paid()
        for o in orders:
            transition_order_with_refund(o.pk, target_status='cancelled')
            self.send_refunds()
        self.assertEqual(self.rzp.refunds, [21090, 15810, 12640 + 1180])
        self.assertEqual(sum(self.rzp.refunds), 50720)
        d = self.client.get(f'{BASE}{self.parent.pk}/').data
        self.assertEqual((d['status'], d['platform_fee_returned']), ('cancelled', True))

    def test_platform_fee_is_kept_when_another_shop_delivers(self):
        restaurant, bakery, juice = self.paid()
        Order.objects.filter(pk=restaurant.pk).update(status='delivered')
        for o in (bakery, juice):
            transition_order_with_refund(o.pk, target_status='rejected')
        self.send_refunds()
        self.assertEqual(sorted(self.rzp.refunds), [12640, 15810])
        self.assertEqual(self.client.get(f'{BASE}{self.parent.pk}/').data['status'], 'completed')

    def test_not_accepted_in_time_refunds_only_that_shop(self):
        restaurant, bakery, juice = self.paid()
        Order.objects.exclude(pk=bakery.pk).update(status='accepted')
        Order.objects.filter(pk=bakery.pk).update(created_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(cancel_unaccepted_orders(), 1)
        self.assertEqual(Refund.objects.get().amount_paise, 15810)
        text = Notification.objects.get(user=self.buyer, type='order_cancelled').message
        self.assertIn('₹158.10', text)
        self.assertNotIn('full refund', text)

    def test_an_unknown_refund_on_razorpay_needs_a_person(self):
        _, bakery, _ = self.paid()
        transition_order_with_refund(bakery.pk, target_status='rejected')
        self.rzp.payments[self.parent.razorpay_payment_id]['amount_refunded'] = 15810      # made by hand on the website
        with self.assertRaises(RefundError):
            process_reserved_refund(Refund.objects.get().pk)
        self.assertEqual(Refund.objects.get().processing_state, 'requires_review')
        self.assertEqual(self.rzp.refunds, [])

    def test_refunds_can_never_be_more_than_the_payment(self):
        restaurant, bakery, _ = self.paid()
        transition_order_with_refund(bakery.pk, target_status='rejected')
        Refund.objects.update(amount_paise=40000)
        with self.assertRaises(RefundError):
            transition_order_with_refund(restaurant.pk, target_status='rejected')
        restaurant.refresh_from_db()
        self.assertEqual(restaurant.status, 'placed')

    # ── who can see what ─────────────────────────────────────────────────────
    def test_only_the_buyer_sees_the_whole_checkout(self):
        restaurant, bakery, _ = self.paid()
        url = f'{BASE}{self.parent.pk}/'
        self.assertEqual(len(self.client.get(url).data['orders']), 3)
        seller = self.login(self.shops[0].user)
        self.assertEqual(seller.get(url).status_code, 404)
        self.assertIn(seller.post(f'/api/orders/{bakery.pk}/status/', {'status': 'accepted'}, format='json').status_code, (403, 404))
        # The link to the whole payment is only for the buyer.
        self.assertEqual(self.client.get(f'/api/orders/{bakery.pk}/').data['multi_checkout'], self.parent.pk)
        self.assertEqual({o['multi_checkout'] for o in self.client.get('/api/orders/mine/').data['orders']}, {self.parent.pk})
        self.assertNotIn('multi_checkout', seller.get(f'/api/orders/{restaurant.pk}/').data)
        text = str(seller.get('/api/orders/vendor/').data)
        self.assertNotIn(str(self.parent.pk), text)
        self.assertIn(restaurant.order_number, text)
        self.assertNotIn(bakery.order_number, text)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locking')
class MultiPaymentTogetherTests(Setup, TransactionTestCase):
    def together(self, *jobs):
        start, errors = threading.Barrier(len(jobs)), []

        def run(job):
            close_old_connections()
            try:
                start.wait(10)
                job()
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()
        threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        self.assertEqual(errors, [])

    def test_payment_confirmed_twice_at_the_same_time(self):
        oid = self.create().data['razorpay_order_id']
        pid = self.rzp.pay(oid)
        self.together(*[lambda: self.confirm(oid, pid)] * 4)
        self.assertEqual(Order.objects.count(), 3)

    def test_same_tap_at_the_same_time(self):
        body = self.body()
        answers = []
        self.together(*[lambda: answers.append(self.create(body).data['razorpay_order_id'])] * 4)
        self.assertEqual((MultiShopCheckout.objects.count(), len(answers), len(set(answers))), (1, 4, 1))

    def test_all_shops_cancel_at_the_same_time(self):
        orders = self.paid()
        self.together(*[lambda o=o: transition_order_with_refund(o.pk, target_status='rejected') for o in orders])
        self.assertEqual(sum(Refund.objects.values_list('amount_paise', flat=True)), 50720)      # the fee once
