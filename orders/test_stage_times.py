from decimal import Decimal

from django.test import TestCase

from orders.models import Order
from users.models import User
from vendors.models import Vendor


class StageTimeTests(TestCase):
    def test_each_stage_stamped_once(self):
        buyer = User.objects.create(full_name='B', phone_number='9950000001', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9950000002', user_type='vendor')
        dp = User.objects.create(full_name='D', phone_number='9950000003', user_type='delivery_partner')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        o = Order.objects.create(buyer=buyer, vendor=shop, total_amount=Decimal('100'), delivery_address='x', payment_mode='cod')
        self.assertIsNone(Order.objects.get(pk=o.pk).accepted_at)
        o.status = 'accepted'; o.save(update_fields=['status'])
        first = Order.objects.get(pk=o.pk).accepted_at
        self.assertIsNotNone(first)
        o.status = 'preparing'; o.save(update_fields=['status'])
        self.assertEqual(Order.objects.get(pk=o.pk).accepted_at, first)  # not overwritten
        o.delivery_partner = dp; o.dp_status = 'accepted'; o.save(update_fields=['delivery_partner', 'dp_status'])
        o.dp_status = 'picked_up'; o.save(update_fields=['dp_status'])
        o.dp_status = 'delivered'; o.status = 'delivered'; o.save(update_fields=['dp_status', 'status'])
        got = Order.objects.get(pk=o.pk)
        self.assertTrue(got.accepted_at <= got.partner_assigned_at <= got.picked_up_at <= got.delivered_at)
        self.assertIsNone(got.closed_at)

    def test_cancel_stamps_closed(self):
        buyer = User.objects.create(full_name='B', phone_number='9950000011', user_type='buyer')
        owner = User.objects.create(full_name='O', phone_number='9950000012', user_type='vendor')
        shop = Vendor.objects.create(user=owner, shop_name='S', category='restaurant', phone_number='9', address='x', town='Kodur')
        o = Order.objects.create(buyer=buyer, vendor=shop, total_amount=Decimal('100'), delivery_address='x', payment_mode='cod')
        o.status = 'rejected'; o.save()
        self.assertIsNotNone(Order.objects.get(pk=o.pk).closed_at)
