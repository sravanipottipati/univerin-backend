"""Restaurant menus on the admin website: who may change them, the checks, and the history."""
import json
from decimal import Decimal as D
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from orders.models import Notification
from users.models import User
from vendors.models import FoodCategory, Product, ProductVariant, Vendor

from .models import AdminRole, AuditLog
from .test_alerts_reports import csrf
from .test_dashboard import API, signed_in


@override_settings(DEBUG=False)
class MenuTests(TestCase):
    def setUp(self):
        self.shop = self.make_shop('9930000001', 'Biryani House', 'Nellore')
        self.other = self.make_shop('9930000002', 'Kavali Tiffins', 'Kavali')
        self.c = signed_in('town_admin', towns=['Nellore'])

    def make_shop(self, phone, name, town):
        u = User.objects.create(full_name=name, phone_number=phone, user_type='vendor')
        return Vendor.objects.create(user=u, shop_name=name, category='restaurant', phone_number='9', address='x', town=town)

    def form(self, **kw):
        return {'name': 'Chicken Biryani', 'category': 'Biryani & Rice', 'subcategory': 'Biryani', 'food_type': 'non_veg',
                'cuisine': 'Andhra', 'prep_minutes': 20, 'gst_percentage': '5', 'is_available': True, 'is_hidden': False,
                'description': '', 'sizes': [{'name': '', 'regular': '180', 'offer': ''}], **kw}

    def post(self, body, item=None, shop=None, client=None, image=None):
        c = client or self.c
        url = API + f'restaurants/{(shop or self.shop).pk}/menu/' + (f'{item.pk}/' if item else '')
        data, kw = (body, {'format': 'json'}) if image is None else ({'data': json.dumps(body), 'image': image}, {'format': 'multipart'})
        return c.post(url, data, HTTP_X_ADMIN_CSRF=csrf(c), **kw)

    def menu(self):
        return self.c.get(API + f'restaurants/{self.shop.pk}/menu/').data

    def test_town_admin_adds_an_item(self):
        r = self.post(self.form())
        self.assertEqual(r.status_code, 201, r.data)
        p = Product.objects.get()
        self.assertEqual((p.vendor, p.price, p.mrp, p.is_veg, p.prep_minutes, p.is_draft), (self.shop, D('180'), None, False, 20, False))
        self.assertEqual(p.gst_percentage, 0)            # the shop has no GSTIN, as in the seller app
        self.assertEqual(self.menu()['items'][0]['name'], 'Chicken Biryani')
        log = AuditLog.objects.get(action='menu_item_added')
        self.assertEqual((log.actor_email, log.entity_id, log.reason), ('a@univerin.in', str(self.shop.pk), 'Chicken Biryani: ₹180.00'))
        self.assertFalse(Notification.objects.exists())   # no seller alerts for now (founder)

    def test_only_their_own_towns(self):
        self.assertEqual(self.post(self.form(), shop=self.other).status_code, 404)
        self.assertEqual(self.c.get(API + f'restaurants/{self.other.pk}/menu/').status_code, 404)
        p = Product.objects.create(vendor=self.other, name='Dosa', price=D('50'))
        self.assertEqual(self.post({'is_available': False}, item=p).status_code, 404)      # another shop's item
        self.assertFalse(Product.objects.exclude(pk=p.pk).exists())

    def test_who_has_the_permission(self):
        allowed = {r.key for r in AdminRole.objects.all() if r.allows('catalog.manage')}
        self.assertEqual(allowed, {'super_admin', 'regional_admin', 'town_admin', 'catalog_manager'})
        support = signed_in('support', towns=['Nellore'], email='s@univerin.in')
        self.assertEqual(self.post(self.form(), client=support).status_code, 403)
        self.assertFalse(support.get(API + f'restaurants/{self.shop.pk}/').data['can_menu'])
        self.assertTrue(self.c.get(API + f'restaurants/{self.shop.pk}/').data['can_menu'])
        from rest_framework.test import APIClient
        self.assertIn(APIClient().post(API + f'restaurants/{self.shop.pk}/menu/', self.form(), format='json').status_code, (401, 403))
        self.assertFalse(Product.objects.exists())

    def test_sizes_and_offers(self):
        self.post(self.form(sizes=[{'name': 'Full', 'regular': '300', 'offer': '270'}, {'name': 'Half', 'regular': '160', 'offer': ''}]))
        p = Product.objects.get()
        self.assertEqual((p.price, p.mrp), (D('160'), None))      # the cheapest size
        self.assertEqual({v.name: (v.price, v.mrp) for v in p.variants.all()}, {'Full': (D('270'), D('300')), 'Half': (D('160'), None)})
        item = self.menu()['items'][0]
        full, half = [next(s for s in item['sizes'] if s['name'] == n) for n in ('Full', 'Half')]
        self.assertEqual((full['regular'], full['offer']), ('300.00', '270.00'))
        # Change one size, remove nothing: the same size stays the same record.
        r = self.post({**item, 'sizes': [full, {**half, 'regular': '170', 'available': False}]}, item=p)
        self.assertEqual(r.status_code, 200, r.data)
        kept = ProductVariant.objects.get(pk=half['id'])
        self.assertEqual((kept.price, kept.is_available, kept.stock_quantity), (D('170'), False, 0))
        # Back to one plain price.
        self.post({**r.data['item'], 'sizes': [{'name': '', 'regular': '200', 'offer': ''}]}, item=p)
        p.refresh_from_db()
        self.assertEqual((p.price, p.variants.count()), (D('200'), 0))

    def test_edit_keeps_extras_and_writes_old_and_new_price(self):
        self.post(self.form())
        extras = [{'name': 'Spice', 'type': 'single', 'required': False, 'options': [{'name': 'Hot', 'price': '0.00'}]}]
        Product.objects.update(customisations=extras, combo_items=[{'name': 'Coke', 'qty': 1}, {'name': 'Rice', 'qty': 1}])
        item = self.menu()['items'][0]
        self.assertEqual((item['has_extras'], item['is_combo']), (True, True))
        p = Product.objects.get()
        r = self.post({**item, 'sizes': [{'name': '', 'regular': '199', 'offer': ''}]}, item=p)
        self.assertEqual(r.status_code, 200, r.data)
        p.refresh_from_db()
        self.assertEqual((p.price, p.customisations, len(p.combo_items)), (D('199'), extras, 2))
        log = AuditLog.objects.get(action='menu_item_changed')
        self.assertEqual(log.reason, 'Chicken Biryani: ₹180.00 → ₹199.00')
        self.assertEqual((log.before['regular'], log.after['regular']), ('180.00', '199.00'))

    def test_an_old_form_cannot_undo_the_sellers_change(self):
        self.post(self.form())
        item, p = self.menu()['items'][0], Product.objects.get()
        p.price = D('210')
        p.save()                                              # the seller changed it in the app
        r = self.post({**item, 'sizes': [{'name': '', 'regular': '190', 'offer': ''}]}, item=p)
        self.assertEqual(r.status_code, 400)
        p.refresh_from_db()
        self.assertEqual(p.price, D('210'))

    def test_turn_off_and_hide(self):
        self.post(self.form())
        p = Product.objects.get()
        self.assertEqual(self.post({'is_available': False}, item=p).status_code, 200)
        p.refresh_from_db()
        self.assertFalse(p.is_available)
        self.assertEqual(AuditLog.objects.latest('id').reason, 'Chicken Biryani: not available')
        self.post({**self.menu()['items'][0], 'is_hidden': True, 'sizes': [{'regular': '180'}]}, item=p)
        p.refresh_from_db()
        self.assertTrue(p.is_draft)

    def test_mistakes_are_explained_and_save_nothing(self):
        bad = [dict(name=' '), dict(category=''), dict(subcategory=''), dict(food_type=''), dict(food_type='fish'), dict(cuisine=''),
               dict(prep_minutes=None), dict(prep_minutes=500), dict(sizes=[]), dict(sizes=[{'regular': '0'}]), dict(sizes=[{'regular': 'abc'}]),
               dict(sizes=[{'regular': 'NaN'}]), dict(sizes=[{'regular': '9999999999'}]), dict(sizes=[{'regular': '100', 'offer': '100'}]),
               dict(sizes=[{'name': 'Half', 'regular': '1'}, {'name': 'half', 'regular': '2'}]),
               dict(sizes=[{'name': 'Half', 'regular': '1'}, {'regular': '2'}]),
               dict(sizes=[{'id': 'x', 'name': 'Half', 'regular': '1'}, {'name': 'Full', 'regular': '2'}])]
        for change in bad:
            r = self.post(self.form(**change))
            self.assertEqual(r.status_code, 400, change)
            self.assertTrue(r.data['error'])
        self.assertFalse(Product.objects.exists() or ProductVariant.objects.exists())
        self.post(self.form())
        self.assertIn('already on this menu', self.post(self.form(name='chicken  BIRYANI')).data['error'])

    def test_photo(self):
        photo = lambda kind='image/jpeg': SimpleUploadedFile('a.jpg', b'photo', kind)
        with patch('cloudinary.uploader.upload_resource', return_value='image/upload/v1/shop2me/products/x.jpg') as up:
            r = self.post(self.form(), image=photo())
        self.assertEqual(r.status_code, 201, r.data)
        up.assert_called_once()
        self.assertTrue(r.data['item']['image'].startswith('https://res.cloudinary.com/'))
        self.assertEqual(self.post(self.form(name='B'), image=photo('image/svg+xml')).status_code, 400)
        with patch('cloudinary.uploader.upload_resource', side_effect=RuntimeError('down')):
            r = self.post(self.form(name='C'), image=photo())
        self.assertIn('nothing was saved', r.data['error'])
        self.assertEqual(Product.objects.count(), 1)

    def test_lists_for_the_form(self):
        FoodCategory.objects.all().delete()
        c = FoodCategory.objects.create(business_type='restaurant', name='Starters')
        c.subcategories.create(name='Veg starters')
        c.subcategories.create(name='Old', is_active=False)
        cake = FoodCategory.objects.create(business_type='bakery', name='Cakes')
        self.assertEqual(self.menu()['categories'], {'Starters': ['Veg starters']})
        Vendor.objects.filter(pk=self.shop.pk).update(extra_categories=['bakery'], gstin='37ABCDE1234F1Z5')
        d = self.menu()
        self.assertEqual((set(d['categories']), d['gst_registered']), ({'Starters', cake.name}, True))
        self.post(self.form())
        self.assertEqual(Product.objects.get().gst_percentage, D('5'))

    def test_combo_like_the_seller_app(self):
        r = self.post(self.form(name='Biryani Combo', is_combo=True,
                                combo_items=[{'name': 'Chicken Biryani', 'qty': 1}, {'name': ' Coke ', 'qty': 2}, {'name': '', 'qty': 1}]))
        self.assertEqual(r.status_code, 201, r.data)
        p = Product.objects.get(name='Biryani Combo')
        self.assertEqual(p.combo_items, [{'name': 'Chicken Biryani', 'qty': 1}, {'name': 'Coke', 'qty': 2}])
        self.assertEqual(r.data['item']['combo_items'][1], {'name': 'Coke', 'qty': 2})
        # A combo needs at least one item inside.
        r = self.post(self.form(name='Empty Combo', is_combo=True, combo_items=[{'name': ' ', 'qty': 1}]))
        self.assertEqual(r.status_code, 400)
        self.assertIn('inside the combo', r.data['error'])
        # Back to a single item clears the combo; a form without the field keeps it.
        item = self.post(self.form(name='Biryani Combo', is_combo=False, version=self.menu()['items'][0]['version']), item=p)
        self.assertEqual(item.status_code, 200, item.data)
        p.refresh_from_db()
        self.assertEqual(p.combo_items, [])
