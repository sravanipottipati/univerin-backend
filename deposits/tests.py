import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from delivery_partner.models import DeliveryPartner
from delivery_partner import test_matching
from delivery_partner.matching import find_nearby_delivery_partners
from deposits.models import DepositAccount, DepositTransaction
from deposits.rules import can_take_orders
from users.models import User

SECRET, HOOK = 'test_key_secret', 'test_hook_secret'


def razorpay(captured=True, amount=100000, rid='order_DEP1'):
    c = MagicMock()
    c.order.create.return_value = {'id': rid}
    c.order.fetch.return_value = {'id': rid, 'currency': 'INR', 'amount': amount}
    c.order.payments.return_value = {'count': 1, 'items': [
        {'id': 'pay_1', 'order_id': rid, 'currency': 'INR', 'amount': amount, 'status': 'captured' if captured else 'authorized'}]}
    return c


def sign(rid, pid):
    return hmac.new(SECRET.encode(), f'{rid}|{pid}'.encode(), hashlib.sha256).hexdigest()


@override_settings(DEPOSIT_TEST_PHONES=('9000001001',), RAZORPAY_WEBHOOK_SECRET=HOOK)
@patch.dict('os.environ', {'RAZORPAY_KEY_SECRET': SECRET, 'RAZORPAY_KEY_ID': 'rzp_test_x'})
class DepositTests(TestCase):
    def setUp(self):
        test_matching.NearbyDeliveryPartnerMatchingTests.setUp(self)              # partners near a shop, all approved and online
        self.dp = self.partners[0]
        User.objects.filter(pk=self.dp.user_id).update(phone_number='9000001001')
        self.dp.user.refresh_from_db()
        self.c = APIClient(); self.c.force_authenticate(self.dp.user)

    def pay(self, rp):
        with patch('deposits.pay.client', return_value=rp):
            return self.c.post('/api/dp/deposit/pay/').data

    def verify(self, rp, rid='order_DEP1', pid='pay_1', sig=None):
        with patch('deposits.pay.client', return_value=rp):
            return self.c.post('/api/dp/deposit/verify/', {'razorpay_order_id': rid, 'razorpay_payment_id': pid,
                                                          'razorpay_signature': sig or sign(rid, pid)}, format='json')

    def test_test_rider_must_pay_others_are_untouched(self):
        other = self.partners[1].user
        self.assertTrue(can_take_orders(other))                     # switch is only for the test number
        self.assertFalse(can_take_orders(self.dp.user))
        d = self.c.get('/api/dp/deposit/').data
        self.assertEqual((d['required'], d['status'], d['due']), (True, 'not_paid', '1000.00'))
        self.assertNotIn(self.dp.user_id, [p.user_id for p, _ in find_nearby_delivery_partners(self.vendor)])
        r = self.c.post('/api/dp/duty/toggle/', {'is_online': True}, format='json')
        self.assertEqual((r.status_code, r.data['deposit_required']), (403, True))
        self.assertEqual(self.c.post('/api/dp/duty/toggle/', {'is_online': False}, format='json').status_code, 200)  # offline always works

    def test_pay_verify_once_and_go_online(self):
        rp = razorpay()
        first = self.pay(rp)
        self.assertEqual((first['razorpay_order_id'], first['amount']), ('order_DEP1', 100000))
        self.assertEqual(self.pay(rp)['razorpay_order_id'], 'order_DEP1')      # asking again: same order
        self.assertEqual(rp.order.create.call_count, 1)
        self.assertEqual(self.verify(rp, sig='bad').status_code, 400)
        self.assertEqual(self.verify(razorpay(captured=False)).status_code, 202)  # not captured yet: not paid
        self.assertFalse(can_take_orders(self.dp.user))
        r = self.verify(rp)
        self.assertEqual((r.status_code, r.data['status'], r.data['balance']), (200, 'paid', '1000.00'))
        # The same payment again, from the app and from Razorpay's webhook: counted once.
        self.verify(rp)
        body = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': {'id': 'pay_1', 'order_id': 'order_DEP1'}}}}).encode()
        with patch('deposits.pay.client', return_value=rp):
            w = APIClient().post('/api/payments/razorpay/webhook/', body, content_type='application/json',
                                 HTTP_X_RAZORPAY_SIGNATURE=hmac.new(HOOK.encode(), body, hashlib.sha256).hexdigest())
        self.assertEqual(w.status_code, 200)
        acc = DepositAccount.objects.get(partner=self.dp.user)
        self.assertEqual((acc.lines.count(), acc.balance, acc.collected), (1, Decimal('1000.00'), Decimal('1000.00')))
        self.assertTrue(acc.ledger_matches())
        self.assertTrue(can_take_orders(self.dp.user))
        self.assertEqual(self.c.post('/api/dp/duty/toggle/', {'is_online': True}, format='json').status_code, 200)
        self.assertEqual(self.c.post('/api/dp/deposit/pay/').status_code, 409)   # nothing more to pay
        ref = acc.lines.get().reference
        pdf = self.c.get(f'/api/dp/deposit/receipt/{ref}/')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        stranger = APIClient(); stranger.force_authenticate(self.partners[1].user)
        self.assertEqual(stranger.get(f'/api/dp/deposit/receipt/{ref}/').status_code, 404)

    def test_webhook_alone_pays_when_the_app_closed(self):
        rp = razorpay()
        self.pay(rp)
        body = json.dumps({'event': 'order.paid', 'payload': {'order': {'entity': {'id': 'order_DEP1'}}}}).encode()
        self.assertEqual(APIClient().post('/api/payments/razorpay/webhook/', body, content_type='application/json',
                                          HTTP_X_RAZORPAY_SIGNATURE='wrong').status_code, 400)
        with patch('deposits.pay.client', return_value=rp):
            APIClient().post('/api/payments/razorpay/webhook/', body, content_type='application/json',
                             HTTP_X_RAZORPAY_SIGNATURE=hmac.new(HOOK.encode(), body, hashlib.sha256).hexdigest())
        self.assertTrue(can_take_orders(self.dp.user))

    def test_opening_the_screen_finds_a_payment_the_phone_lost(self):
        rp = razorpay()
        self.pay(rp)
        with patch('deposits.pay.client', return_value=rp):
            self.assertEqual(self.c.get('/api/dp/deposit/').data['status'], 'paid')

    def test_amount_setting_does_not_charge_existing_accounts(self):
        self.c.get('/api/dp/deposit/')                              # account made at ₹1,000
        from adminpanel.models import AdminSetting
        AdminSetting.objects.create(key='deposit-amount', value={'amount': '1500'})
        self.assertEqual(self.c.get('/api/dp/deposit/').data['required_amount'], '1000.00')
        new = self.partners[2].user
        User.objects.filter(pk=new.pk).update(phone_number='9000001002')
        with self.settings(DEPOSIT_TEST_PHONES=('9000001001', '9000001002')):
            new.refresh_from_db()
            c = APIClient(); c.force_authenticate(new)
            self.assertEqual(c.get('/api/dp/deposit/').data['required_amount'], '1500.00')

    def test_ledger_lines_cannot_change(self):
        rp = razorpay()
        self.pay(rp); self.verify(rp)
        line = DepositTransaction.objects.get()
        line.amount = Decimal('1')
        with self.assertRaises(ValueError):
            line.save()
        with self.assertRaises(ValueError):
            line.delete()

    def test_accept_and_take_over_need_the_deposit(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from django.utils import timezone
        from orders.models import DeliveryOffer, Order
        buyer = get_user_model().objects.create_user(phone_number='9000001099', full_name='B', user_type='buyer')
        o = Order.objects.create(buyer=buyer, vendor=self.vendor, status='accepted', total_amount=200, delivery_address='x',
                                 dp_status='offered')
        DeliveryOffer.objects.create(order=o, delivery_partner=self.dp.user, status='pending', expires_at=timezone.now() + timedelta(seconds=20))
        r = self.c.post(f'/api/dp/orders/{o.pk}/accept/')
        self.assertEqual((r.status_code, r.data['deposit_required']), (403, True))
        o.refresh_from_db()
        self.assertIsNone(o.delivery_partner_id)
        # Take over another rider's order: also needs the deposit.
        mine = Order.objects.create(buyer=buyer, vendor=self.vendor, status='dispatched', total_amount=200, delivery_address='x',
                                    dp_status='picked_up', delivery_partner=self.partners[1].user)
        a = APIClient(); a.force_authenticate(self.partners[1].user)
        code = a.post(f'/api/dp/orders/{mine.pk}/transfer/', {'reason': 'vehicle'}, format='json').data['transfer']['code']
        self.assertEqual(self.c.post('/api/dp/transfer/', {'code': code}, format='json').status_code, 403)

    def test_a_running_delivery_is_not_stopped(self):
        """A rider who has an order keeps delivering it, even without a deposit (document section 6)."""
        from django.contrib.auth import get_user_model
        from orders.models import Order
        buyer = get_user_model().objects.create_user(phone_number='9000001098', full_name='B', user_type='buyer')
        o = Order.objects.create(buyer=buyer, vendor=self.vendor, status='preparing', total_amount=200, delivery_address='x',
                                 dp_status='accepted', delivery_partner=self.dp.user)
        r = self.c.post(f'/api/dp/orders/{o.pk}/status/', {'dp_status': 'arrived_at_shop'}, format='json')
        self.assertNotEqual(r.status_code, 403)
