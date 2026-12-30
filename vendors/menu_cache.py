"""Ready-made shop menus for the home list (launch speed, 30 Dec 2026).

A shop's menu is the same for every buyer, but the home list built it again for every visitor:
968 dishes took about 0.7 s each time. Now each menu is built once and kept in this worker's
memory. A change to a dish or size bumps the shop's version (shared by all workers through the
default cache), so buyers see changes at once; a menu is also rebuilt after MENU_SECONDS anyway.
"""
from django.core.cache import cache, caches
from django.db.models.signals import post_delete, post_save

MENU_SECONDS = 60


def _version_key(vendor_id):
    return f'menuv:{vendor_id}'


def bump(vendor_id):
    try:
        cache.set(_version_key(vendor_id), cache.get(_version_key(vendor_id), 0) + 1, None)
    except Exception:  # noqa: BLE001 - a cache problem must never stop a seller saving a dish
        pass


def menus(shops, build):
    """{shop id: products list}. `build(list of shops)` makes the missing ones (prefetched once)."""
    fast = caches['menus']
    try:
        versions = cache.get_many([_version_key(s.pk) for s in shops])
    except Exception:  # noqa: BLE001
        versions = {}
    keys = {s.pk: f'menu:{s.pk}:{versions.get(_version_key(s.pk), 0)}' for s in shops}
    found = fast.get_many(list(keys.values()))
    out = {pk: found[k] for pk, k in keys.items() if k in found}
    missing = [s for s in shops if s.pk not in out]
    if missing:
        made = build(missing)
        for s in missing:
            out[s.pk] = made[s.pk]
            fast.set(keys[s.pk], made[s.pk], MENU_SECONDS)
    return out


def _changed(sender, instance, **kwargs):
    vendor_id = getattr(instance, 'vendor_id', None)
    if vendor_id is None and getattr(instance, 'product_id', None):
        from .models import Product
        vendor_id = Product.objects.filter(pk=instance.product_id).values_list('vendor_id', flat=True).first()
    if vendor_id:
        bump(vendor_id)


def connect():
    from .models import Product, ProductVariant
    for model in (Product, ProductVariant):
        post_save.connect(_changed, sender=model, dispatch_uid=f'menu-cache-save-{model.__name__}')
        post_delete.connect(_changed, sender=model, dispatch_uid=f'menu-cache-delete-{model.__name__}')


def _veg(p):
    return p.get('food_type') in ('veg', 'vegan') if p.get('food_type') else p.get('is_veg') is not False


def card_facts(products, category=''):
    """What a restaurant card needs from its menu (same rules as the app's vegMode.js and shopTags)."""
    live = [p for p in products if not p.get('is_draft')]
    tags = []
    for key in ('cuisine', 'category'):
        for p in products:
            t = p.get(key)
            if t and t not in tags and len(tags) < 3 and not (key == 'category' and t.replace('_', '').isalpha() and t.islower()):
                tags.append(t)
    return {'has_veg': (not products) or any(_veg(p) for p in live), 'pure_veg': bool(live) and all(_veg(p) for p in live),
            'tags': tags, 'dish_count': len(live)}
