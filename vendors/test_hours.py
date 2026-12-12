from datetime import datetime
from zoneinfo import ZoneInfo

from django.test import TestCase

from users.models import User
from vendors.hours import clean_breaks, status
from vendors.models import Vendor

IST = ZoneInfo('Asia/Kolkata')


def at(day, hh, mm=0):  # 14 Dec 2026 is a Monday
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


class HoursTests(TestCase):
    def shop(self, **kw):
        u = User.objects.create(full_name='O', phone_number=f'99300{Vendor.objects.count():05d}', user_type='vendor')
        base = dict(user=u, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur')
        base.update(kw)
        return Vendor.objects.create(**base)

    def test_no_timings_follows_switch(self):
        v = self.shop()
        self.assertTrue(status(v, at(14, 3))['open'])
        v.is_open = False
        self.assertEqual(status(v, at(14, 12))['reason'], 'switched_off')

    def test_hours_and_breaks(self):
        v = self.shop(opening_time='9:00 AM', closing_time='9:00 PM',
                      breaks=[{'start': '2:00 PM', 'end': '4:00 PM'}, {'start': '6:30 PM', 'end': '7:00 PM'}])
        self.assertEqual(status(v, at(14, 8, 59)), {'open': False, 'reason': 'before_opening', 'opens_at': '9:00 AM'})
        self.assertTrue(status(v, at(14, 13, 59))['open'])
        self.assertEqual(status(v, at(14, 15)), {'open': False, 'reason': 'break', 'opens_at': '4:00 PM'})
        self.assertTrue(status(v, at(14, 16))['open'])
        self.assertEqual(status(v, at(14, 18, 45))['reason'], 'break')
        self.assertEqual(status(v, at(14, 21)), {'open': False, 'reason': 'after_closing', 'opens_at': 'Tomorrow 9:00 AM'})

    def test_overnight_and_holiday(self):
        v = self.shop(opening_time='6:00 PM', closing_time='2:00 AM', weekly_off='Tuesday')
        self.assertTrue(status(v, at(14, 23))['open'])
        self.assertTrue(status(v, at(15, 1))['open'])   # Monday's shift, after midnight
        self.assertEqual(status(v, at(15, 19))['reason'], 'holiday')  # Tuesday
        self.assertEqual(status(v, at(15, 19))['opens_at'], 'Tomorrow 6:00 PM')

    def test_clean_breaks(self):
        ok, err = clean_breaks([{'start': '4:00 PM', 'end': '4:30 PM'}, {'start': '2:00 pm', 'end': '3:00 PM'}], '9:00 AM', '9:00 PM')
        self.assertIsNone(err)
        self.assertEqual(ok[0], {'start': '2:00 PM', 'end': '3:00 PM'})
        self.assertIsNotNone(clean_breaks([{'start': '2:00 PM', 'end': '4:00 PM'}, {'start': '3:00 PM', 'end': '5:00 PM'}], '9:00 AM', '9:00 PM')[1])
        self.assertIsNotNone(clean_breaks([{'start': '7:00 AM', 'end': '8:00 AM'}], '9:00 AM', '9:00 PM')[1])
        self.assertIsNotNone(clean_breaks([{'start': '2 PM', 'end': '4:00 PM'}])[1])

    def test_extra_category_filter_and_serializer(self):
        from rest_framework.test import APIClient
        v = self.shop(category='cafe', extra_categories=['bakery'], status='approved', is_visible=True,
                      latitude=14.1, longitude=79.1)
        from vendors.serializers import VendorSerializer
        self.assertEqual(VendorSerializer(v).data['categories'], ['cafe', 'bakery'])



class ClosedMessageTests(TestCase):
    def test_messages(self):
        from vendors.hours import closed_message
        self.assertIn('4:00 PM', closed_message({'open': False, 'reason': 'break', 'opens_at': '4:00 PM'}))
        self.assertIn('Tomorrow 9:00 AM', closed_message({'open': False, 'reason': 'after_closing', 'opens_at': 'Tomorrow 9:00 AM'}))
        self.assertIn('at 9:00 AM', closed_message({'open': False, 'reason': 'before_opening', 'opens_at': '9:00 AM'}))


class EditShopSecurityTests(TestCase):
    def test_locked_fields_and_bank_change_notice(self):
        from unittest.mock import patch
        from rest_framework.test import APIClient
        from orders.models import Notification
        owner = User.objects.create(full_name='O', phone_number='9932000001', user_type='vendor')
        v = Vendor.objects.create(user=owner, shop_name='S', category='cafe', phone_number='9', address='x', town='Kodur',
                                  min_order=350, bank_account_number='111122223333', bank_ifsc_code='SBIN0001234')
        c = APIClient(); c.force_authenticate(owner)
        with patch('orders.push_service.queue_push_notification'):
            c.patch('/api/vendors/myshop/', {'category': 'bakery', 'min_order': 0, 'bank_account_number': '999988887777'}, format='json')
        v.refresh_from_db()
        self.assertEqual((v.category, int(v.min_order)), ('cafe', 350))
        self.assertEqual(v.bank_account_number, '999988887777')
        self.assertIsNotNone(v.bank_changed_at)
        self.assertTrue(Notification.objects.filter(user=owner, title='Bank details changed').exists())
