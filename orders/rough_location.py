"""Rough delivery point (founder, 31 Dec 2026).

Buyers often type an address; in small towns the map answer is the middle of the town, and the order
goes there. Such an order is not stopped: the rider sees a warning in the delivery address and calls the
customer first, and admins get an alert.

Rough means: within ROUGH_METERS of a town's middle point (Admin → Towns & regions), of Google's
answer for the town's name (looked up once and kept), or of the old map screen's default point (Nellore).
"""
import logging
import math

from django.conf import settings
from django.core.cache import cache

log = logging.getLogger(__name__)
ROUGH_METERS = 75     # a real house this close to a town's middle point is rare
OLD_MAP_DEFAULT = (14.4426, 79.9865)          # the app's map screen opened here before 1.0.11
WARNING = '⚠️ Location not exact: call the customer before leaving. '


def _meters(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(h))


def _google_middle(name):
    """Google's point for '<town>, Andhra Pradesh', kept for a week. None when unknown or the lookup fails."""
    key = f'town-middle-google:{name.lower()}'
    hit = cache.get(key)
    if hit is not None:
        return tuple(hit) if hit else None
    point = None
    api = getattr(settings, 'GOOGLE_MAPS_API_KEY', '')
    if api:
        try:
            import requests
            r = requests.get('https://maps.googleapis.com/maps/api/geocode/json',
                             params={'address': f'{name}, Andhra Pradesh, India', 'key': api}, timeout=3)
            loc = (r.json().get('results') or [{}])[0].get('geometry', {}).get('location')
            point = (loc['lat'], loc['lng']) if loc else None
        except Exception:  # noqa: BLE001 - never stop an order for a lookup problem
            log.warning('Town middle lookup failed for %s', name)
            cache.set(key, [], 60 * 60)            # try again in an hour
            return None
    cache.set(key, list(point) if point else [], 7 * 24 * 60 * 60)
    return point


def middles():
    """Every town middle point we know (cached 10 minutes)."""
    hit = cache.get('town-middles')
    if hit is not None:
        return [tuple(p) for p in hit]
    from adminpanel.models import Town
    pts = [OLD_MAP_DEFAULT]
    for name, lat, lng in Town.objects.values_list('name', 'latitude', 'longitude'):
        if lat is not None and lng is not None:
            pts.append((lat, lng))
        g = _google_middle(name)
        if g:
            pts.append(g)
    cache.set('town-middles', [list(p) for p in pts], 10 * 60)
    return pts


MESSAGE = ('Please set your exact delivery location: tap "Use my current location", or move the map pin onto your house. '
           'The pin is now at the middle of the town, so the delivery partner cannot find you.')


def rough_point(lat, lng):
    """True when this point is the middle of a town (or missing). Never raises."""
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False                     # the normal checks already refuse a missing or broken point
    try:
        return any(_meters((lat, lng), p) <= ROUGH_METERS for p in middles())
    except Exception:  # noqa: BLE001
        return False


def refuse(lat, lng, confirmed=False):
    """An error body when ROUGH_LOCATION_BLOCK is on and the point is the middle of a town, else None.
    `confirmed`: the buyer said on the map (app 1.0.11+) that this is exactly their house."""
    if confirmed in (True, 'true', '1', 1):
        return None
    if getattr(settings, 'ROUGH_LOCATION_BLOCK', False) and rough_point(lat, lng):
        return {'error': MESSAGE, 'location_rough': True}
    return None


def is_rough(order, points=None):
    """`points`: middles() already looked up, when checking many orders at once (admin alerts)."""
    lat, lng = order.delivery_latitude, order.delivery_longitude
    if lat is None or lng is None:
        return True
    try:
        return any(_meters((lat, lng), p) <= ROUGH_METERS for p in (points if points is not None else middles()))
    except Exception:  # noqa: BLE001
        return False


def address_for_rider(order):
    """The delivery address as the rider sees it, with the warning in front when the point is rough."""
    text = order.delivery_address or ''
    return (WARNING + text) if is_rough(order) else text
