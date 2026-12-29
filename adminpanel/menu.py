"""A restaurant's menu on the admin website (founder, 18 Dec 2026).

Admins with "Manage categories and menus" add and edit items for the restaurants
of their own towns, so the seller's login OTP is not needed. The same checks as the
seller app apply (vendors/serializers.py) and every change is in the audit log.

An item is never deleted here: old orders point to it. Turned off, it leaves the
buyer's shop page. A draft made in the seller app can be published. Extras stay as the seller set them in the app; combos can be made here too.
"""
import json
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils.dateparse import parse_datetime
from rest_framework.response import Response

from vendors.image_url import https_image_url
from vendors.models import FoodCategory, Product, ProductVariant
from vendors.serializers import AddProductSerializer, AddVariantSerializer

from .auth import AdminPermission, audit
from .restaurants import visible_vendors
from .views import AdminView

IMAGE_TYPES = ('image/jpeg', 'image/png', 'image/webp')
MAX_IMAGE = 8 * 1024 * 1024
MAX_SIZES = 10
TEXT_FIELDS = ('name', 'description', 'category', 'subcategory', 'food_type', 'cuisine')


class MenuError(ValueError):
    pass


def shop_types(vendor):
    return [vendor.category] + [c for c in (vendor.extra_categories or []) if c and c != vendor.category]


def category_lists(vendor):
    """{main category: [subcategories]} for everything this shop sells."""
    out = {}
    for c in FoodCategory.objects.filter(business_type__in=shop_types(vendor), is_active=True).prefetch_related('subcategories'):
        names = out.setdefault(c.name, [])
        names += [s.name for s in c.subcategories.all() if s.is_active and s.name not in names]
    return out


def item_json(p):
    def prices(x):
        offer = x.mrp is not None and x.price < x.mrp
        return {'regular': str(x.mrp if offer else x.price), 'offer': str(x.price) if offer else ''}
    return {
        'id': str(p.id), 'version': p.updated_at.isoformat(), 'name': p.name, 'description': p.description or '',
        'category': p.category, 'subcategory': p.subcategory or '', 'cuisine': p.cuisine,
        'food_type': p.food_type or ('veg' if p.is_veg else 'non_veg'),
        'gst_percentage': str(p.gst_percentage.normalize().quantize(Decimal('1')) if p.gst_percentage == int(p.gst_percentage) else p.gst_percentage),
        'prep_minutes': p.prep_minutes, 'is_available': p.is_available, 'is_hidden': p.is_draft,
        'image': https_image_url(p.image) if p.image else None, **prices(p),
        'sizes': [{'id': str(v.id), 'name': v.name, 'available': v.is_available, **prices(v)} for v in p.variants.all()],
        'has_extras': bool(p.customisations), 'is_combo': bool(p.combo_items),
        'combo_items': [{'name': c.get('name', ''), 'qty': c.get('qty', 1)} for c in (p.combo_items or []) if isinstance(c, dict)],
    }


def first_error(errors):
    while isinstance(errors, (dict, list)) and errors:
        errors = next(iter(errors.values())) if isinstance(errors, dict) else errors[0]
    return str(errors)


def price_pair(row, label):
    """The seller app's rule: `price` is what the buyer pays, `mrp` the regular price when there is an offer."""
    def number(raw):
        try:
            n = Decimal(str(raw).strip())
        except InvalidOperation:
            n = None
        if n is None or not n.is_finite() or n <= 0:
            raise MenuError(f'{label}: enter a price more than ₹0.')
        return n
    regular = number(row.get('regular'))
    if str(row.get('offer') or '').strip():
        offer = number(row['offer'])
        if offer >= regular:
            raise MenuError(f'{label}: the offer price must be lower than the regular price.')
        return {'price': offer, 'mrp': regular}
    return {'price': regular, 'mrp': None}


def read_sizes(data):
    """[(id or None, values)], cheapest price pair. One row without a name = one plain price."""
    rows = data.get('sizes')
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise MenuError('Enter the price.')
    if len(rows) > MAX_SIZES:
        raise MenuError(f'An item can have at most {MAX_SIZES} sizes.')
    out, names = [], set()
    for r in rows:
        name = ' '.join(str(r.get('name') or '').split())
        if len(rows) > 1 and not name:
            raise MenuError('Give every size a name, for example Half and Full.')
        if name.lower() in names:
            raise MenuError(f'The size "{name}" is there twice.')
        names.add(name.lower())
        pair, on = price_pair(r, name or 'Price'), r.get('available') is not False
        out.append((str(r['id']) if r.get('id') else None,
                    {'name': name, **pair, 'is_available': on, 'stock_quantity': 100 if on else 0}))
    return out, min((v for _, v in out), key=lambda v: v['price'])


def save_sizes(product, sizes):
    existing = {str(v.id): v for v in product.variants.all()}
    plain = len(sizes) == 1 and not sizes[0][1]['name']
    keep = set()
    for size_id, values in ([] if plain else sizes):
        if size_id and size_id not in existing:
            raise MenuError('This item was changed by someone else. Close it and open it again.')
        s = AddVariantSerializer(existing.get(size_id), data=values)
        if not s.is_valid():
            raise MenuError(f'{values["name"]}: {first_error(s.errors)}')
        keep.add(str(s.save(product=product).id))
    ProductVariant.objects.filter(product=product).exclude(id__in=keep).delete()


def read_form(request):
    """The form is sent as `data` (JSON) with an optional `image`, or as plain JSON."""
    data = request.data
    if 'data' in data:
        try:
            data = json.loads(data['data'])
        except (TypeError, ValueError):
            raise MenuError('The form could not be read. Please try again.')
    if not isinstance(data, dict):
        raise MenuError('The form could not be read. Please try again.')
    image = request.FILES.get('image')
    if image is not None:
        if image.content_type not in IMAGE_TYPES:
            raise MenuError('Please choose a JPG, PNG or WebP photo.')
        if image.size > MAX_IMAGE:
            raise MenuError('The photo is too large. Please use one under 8 MB.')
    return data, image


def read_values(vendor, data):
    values = {k: ' '.join(str(data.get(k) or '').split()) if k != 'description' else str(data.get(k) or '').strip() for k in TEXT_FIELDS}
    needed = [('name', 'Enter the item name.'), ('category', 'Choose the main category.'),
              ('subcategory', 'Choose the subcategory.'), ('food_type', 'Choose veg or non-veg.')]
    if 'restaurant' in shop_types(vendor):
        needed.append(('cuisine', 'Choose the cuisine.'))
    for key, message in needed:
        if not values[key]:
            raise MenuError(message)
    if data.get('prep_minutes') in (None, ''):
        raise MenuError('Enter the preparation time. Use 0 if it is ready to give.')
    values['prep_minutes'] = data['prep_minutes']
    # As in the seller app: only a GST-registered shop has a GST rate on its items.
    values['gst_percentage'] = (data.get('gst_percentage') or 0) if (vendor.gstin or '').strip() else 0
    # Single item or combo, as in the seller app. A form without the field leaves the combo as it is.
    if 'is_combo' in data:
        lines = data.get('combo_items') if data.get('is_combo') is True else []
        if not isinstance(lines, list):
            raise MenuError('The combo items could not be read. Please try again.')
        if data.get('is_combo') is True and not any(isinstance(c, dict) and str(c.get('name') or '').strip() for c in lines):
            raise MenuError('Add at least one item inside the combo.')
        values['combo_items'] = lines
    values['is_available'] = data.get('is_available') is not False
    values['is_draft'] = data.get('is_hidden') is True
    return values


def summary(item):
    """What the audit log keeps for one item."""
    keys = ('name', 'category', 'subcategory', 'food_type', 'cuisine', 'description', 'regular', 'offer', 'gst_percentage',
            'prep_minutes', 'is_available', 'is_hidden', 'combo_items')
    out = {k: item[k] for k in keys}
    out['sizes'] = [{k: s[k] for k in ('name', 'regular', 'offer', 'available')} for s in item['sizes']]
    out['photo'] = item['image'] or ''
    return out


def price_text(item):
    return ', '.join(f'{s["name"]} ₹{s["offer"] or s["regular"]}' for s in item['sizes']) or f'₹{item["offer"] or item["regular"]}'


class RestaurantMenuView(AdminView):
    permission_classes = [AdminPermission.require('catalog.manage')]

    def get(self, request, vendor_id, item_id=None):
        if item_id is not None:          # one item is only changed or removed here, never opened
            return Response({'error': 'Open the menu instead.'}, status=405)
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        items = v.products.prefetch_related('variants').order_by('category', 'name')
        return Response({'items': [item_json(p) for p in items], 'categories': category_lists(v),
                         'needs_cuisine': 'restaurant' in shop_types(v), 'gst_registered': bool((v.gstin or '').strip())})

    def post(self, request, vendor_id, item_id=None):
        v = visible_vendors(request.user).filter(id=vendor_id).first()
        if not v:
            return Response({'error': 'Not found'}, status=404)
        try:
            data, image = read_form(request)
            with transaction.atomic():
                product = self.save(request, v, item_id, data, image)
        except Product.DoesNotExist:
            return Response({'error': 'This item is no longer on the menu.'}, status=404)
        except MenuError as exc:
            return Response({'error': str(exc)}, status=400)
        return Response({'ok': True, 'item': item_json(product)}, status=200 if item_id else 201)

    def save(self, request, v, item_id, data, image):
        product, before = None, None
        if item_id:
            product = Product.objects.select_for_update().get(id=item_id, vendor=v)
            before = item_json(product)
            if set(data) == {'is_available'}:      # the quick On/Off switch in the list
                product.is_available = data['is_available'] is True
                product.save(update_fields=['is_available', 'updated_at'])
                return self.log(request, v, product, before)
            if parse_datetime(str(data.get('version') or '')) != product.updated_at:
                raise MenuError('The seller or another admin changed this item meanwhile. Close it and open it again.')
        values = read_values(v, data)
        if not item_id and v.products.filter(name__iexact=values['name']).exists():
            raise MenuError(f'"{values["name"]}" is already on this menu. Edit that item instead.')
        sizes, cheapest = read_sizes(data)
        values.update(price=cheapest['price'], mrp=cheapest['mrp'])
        s = AddProductSerializer(product, data=values, partial=bool(product))
        if not s.is_valid():
            field = next(iter(s.errors))
            raise MenuError(f'{field.replace("_", " ").capitalize()}: {first_error(s.errors)}')
        product = s.save(vendor=v)
        save_sizes(product, sizes)
        if image is not None:
            product.image = image
            try:
                product.save(update_fields=['image', 'updated_at'])
            except Exception:      # nothing is half saved: the whole item is undone
                import logging
                logging.getLogger(__name__).exception('Menu photo upload failed')
                raise MenuError('The photo could not be uploaded, so nothing was saved. Please try again.')
        return self.log(request, v, product, before)

    @staticmethod
    def log(request, v, product, before):
        product = Product.objects.prefetch_related('variants').get(pk=product.pk)
        new = summary(item_json(product))
        if before is None:
            audit(request, 'menu_item_added', entity='restaurant', entity_id=v.id, after={'item': str(product.id), 'shop': v.shop_name, **new},
                  reason=f'{product.name}: {price_text(item_json(product))}')
            return product
        old = summary(before)
        changed = [k for k in new if new[k] != old[k]]
        if changed:
            prices = price_text(before), price_text(item_json(product))
            if prices[0] != prices[1]:
                what = f'{prices[0]} → {prices[1]}'
            elif changed == ['is_available']:
                what = 'available' if product.is_available else 'not available'
            else:
                what = 'changed ' + ', '.join(k.replace('is_', '').replace('_', ' ') for k in changed)
            audit(request, 'menu_item_changed', entity='restaurant', entity_id=v.id,
                  before={'item': str(product.id), **{k: old[k] for k in changed}},
                  after={'item': str(product.id), 'shop': v.shop_name, **{k: new[k] for k in changed}}, reason=f'{product.name}: {what}')
        return product
