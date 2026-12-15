"""Buyer cancellation rules (founder, 15 Dec 2026)."""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import DeliveryOffer, Notification, Order, OrderCancelOtp, Refund
from users.models import User
from vendors.models import Vendor
from wallet.models import WalletTransaction


class BuyerCancelTests(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='B', phone_number='9980000001', user_type='buyer')
        self.owner = User.objects.create(full_name='O', phone_number='9980000002', user_type='vendor')
        self.rider = User.objects.create(full_name='R', phone_number='9980000003', user_type='delivery_partner')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        self.c = APIClient(); self.c.force_authenticate(self.buyer)

    def order(self, status='accepted', **kw):
        kw.setdefault('ready_at', timezone.now() + timedelta(minutes=20))
        n = Order.objects.count()
        return Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=D('310'), status=status, delivery_address='x',
                                    payment_mode='online', payment_status='paid', razorpay_order_id=f'order_{n}', razorpay_payment_id=f'pay_{n}', **kw)

    def cancel(self, o, **body):
        return self.c.post(f'/api/orders/{o.id}/cancel/', body, format='json')

    def send(self, o, ok=True):
        with patch('users.sms.send_otp_sms', return_value=ok) as sms:
            return self.c.post(f'/api/orders/{o.id}/cancel/otp/'), sms

    def test_before_accept_no_otp_full_refund(self):
        o = self.order('placed')
        self.assertEqual(self.cancel(o).status_code, 200)
        self.assertEqual(Refund.objects.get(order=o).amount_paise, 31000)     # platform fee included

    def test_after_accept_needs_the_otp_and_frees_the_partner(self):
        o = self.order(delivery_partner=self.rider, dp_status='accepted')
        WalletTransaction.objects.create(vendor=self.shop, order=o, amount=D('10'), transaction_type='debit', description='x')
        r = self.cancel(o)
        self.assertEqual((r.status_code, r.data['otp_required']), (409, True))
        r, sms = self.send(o)
        self.assertEqual((r.status_code, r.data['phone_last4']), (200, '0001'))
        code = OrderCancelOtp.objects.get(order=o).code
        sms.assert_called_once_with('9980000001', code)
        self.assertEqual(self.cancel(o, otp='000000').status_code, 400)
        self.assertEqual(OrderCancelOtp.objects.get(order=o).attempts, 1)     # the wrong try is remembered
        self.assertEqual(self.cancel(o, otp=code).status_code, 200)
        o.refresh_from_db()
        self.assertEqual((o.status, o.delivery_partner, o.dp_status), ('cancelled', None, 'unassigned'))
        self.assertEqual(Refund.objects.get(order=o).amount_paise, 31000)
        self.assertFalse(WalletTransaction.objects.filter(order=o).exists())
        told = set(Notification.objects.filter(order=o, type='order_cancelled').values_list('user_id', flat=True))
        self.assertEqual(told, {self.buyer.id, self.owner.id, self.rider.id})
        self.assertEqual(self.cancel(o, otp=code).status_code, 409)           # never twice

    def test_pending_partner_offer_is_withdrawn(self):
        o = self.order(dp_status='offered')
        offer = DeliveryOffer.objects.create(order=o, delivery_partner=self.rider, expires_at=timezone.now() + timedelta(minutes=1))
        self.send(o)
        self.assertEqual(self.cancel(o, otp=OrderCancelOtp.objects.get(order=o).code).status_code, 200)
        offer.refresh_from_db()
        self.assertEqual(offer.status, 'cancelled')

    def test_after_cooking_starts_only_support(self):
        for o in (self.order('preparing'), self.order('dispatched'), self.order(ready_at=timezone.now() - timedelta(minutes=1))):
            r = self.cancel(o, otp='123456')
            self.assertEqual((r.status_code, r.data['cancel_mode']), (409, 'support'))
            self.assertEqual(self.send(o)[0].status_code, 409)

    def test_cooking_started_after_the_otp_was_sent(self):
        o = self.order()
        self.send(o)
        Order.objects.filter(pk=o.pk).update(status='preparing')
        self.assertEqual(self.cancel(o, otp=OrderCancelOtp.objects.get(order=o).code).status_code, 409)
        self.assertFalse(Refund.objects.filter(order=o).exists())

    def test_otp_limits(self):
        o = self.order()
        self.send(o)
        self.assertEqual(self.send(o)[0].status_code, 429)                    # too soon
        code = OrderCancelOtp.objects.get(order=o).code
        for _ in range(5):
            self.cancel(o, otp='000000')
        self.assertEqual(self.cancel(o, otp=code).status_code, 400)           # locked, even with the right code
        OrderCancelOtp.objects.filter(order=o).update(attempts=0, expires_at=timezone.now())
        self.assertEqual(self.cancel(o, otp=code).status_code, 400)           # expired
        self.assertFalse(Refund.objects.exists())

    def test_sms_failure_and_other_buyers(self):
        o = self.order()
        self.assertEqual(self.send(o, ok=False)[0].status_code, 503)
        self.assertEqual(self.send(o)[0].status_code, 200)                    # may retry at once
        self.c.force_authenticate(self.owner)
        self.assertEqual(self.cancel(o).status_code, 404)

    def test_old_app_path_still_works_before_accept(self):
        o = self.order('placed')
        r = self.c.post(f'/api/orders/{o.id}/status/', {'status': 'cancelled'}, format='json')
        self.assertEqual((r.status_code, r.data['order']['status']), (200, 'cancelled'))
