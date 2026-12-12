from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from billing.models import IncentiveRule
from delivery_partner.models import AvailabilityPreference, DeliveryPartner
from offers.models import CouponClaim, RestaurantCoupon
from orders.models import Notification, Order
from orders.nudges import coupon_reminders, demand_alerts
from users.models import User
from vendors.models import Vendor


@patch('orders.push_service.queue_push_notification')
class NudgeTests(TestCase):
    def setUp(self):
        owner = User.objects.create(full_name='O', phone_number='9890000001', user_type='vendor')
        self.shop = Vendor.objects.create(user=owner, shop_name='Kodur Cafe', category='cafe', phone_number='9', address='x', town='Kodur')
        self.buyer = User.objects.create(full_name='B', phone_number='9890000002', user_type='buyer')

    def test_coupon_reminder_once(self, _push):
        now = timezone.now()
        c = RestaurantCoupon.objects.create(vendor=self.shop, name='Tea', code='TEA', discount_type='flat', discount_value=Decimal('20'),
                                            starts_at=now - timedelta(days=2), ends_at=now + timedelta(hours=10), status='active')
        CouponClaim.objects.create(coupon=c, buyer=self.buyer, token='t' * 30, short_code='ABCD2345')
        self.assertEqual(coupon_reminders(), 1)
        self.assertEqual(coupon_reminders(), 0)
        self.assertIn('Kodur Cafe', Notification.objects.get(type='coupon').message)

    def test_demand_alert_to_offline_partners_once_an_hour(self, _push):
        mk = lambda i, online=False: DeliveryPartner.objects.create(
            user=User.objects.create(full_name=f'P{i}', phone_number=f'98900001{i:02d}', user_type='delivery_partner', town='Kodur'),
            status='approved', is_online=online)
        off, away, on = mk(1), mk(2), mk(3, online=True)
        AvailabilityPreference.objects.create(partner=away, unavailable_until=timezone.localdate() + timedelta(days=1))
        o = Order.objects.create(buyer=self.buyer, vendor=self.shop, total_amount=Decimal('200'), delivery_address='x',
                                 payment_mode='cod', status='preparing')
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(minutes=5))
        # One free partner online and one waiting order: enough, no alert.
        self.assertEqual(demand_alerts(), 0)
        on.is_online = False; on.save()
        IncentiveRule.objects.create(kind='rain', name='Rain', town='Kodur', amount=Decimal('15'))
        self.assertEqual(demand_alerts(), 2)   # off + the one who just went offline; not the one "away"
        msg = Notification.objects.filter(type='demand').first().message
        self.assertIn('Rain bonus +₹15', msg)
        self.assertIn('only if you would like', msg)
        self.assertEqual(demand_alerts(), 0)   # not again within the hour
