"""One spelling per town (founder, 11 Dec 2026).

Shops and delivery partners type or auto-detect their town, so the same town
can arrive as "Rajampeta", "rajampet " or "Rajampet". When the text is close
to a town set up on Towns & regions, it is saved with that town's spelling,
so admin scopes and reports count it in the right town. Unknown towns are
kept as typed (only trimmed), so nothing is lost.

Villages (founder, 19 Dec 2026): a town can have an area, a centre and a radius in km.
A shop whose typed town is not one of ours, like Utukuru, takes the town whose area it
is in. A name in a town's village list does the same without a location.
"""
import difflib
import math
import re

from django.db.models.signals import pre_save


def _key(name):
    return re.sub(r'[^a-z]', '', (name or '').lower())


def km_between(a_lat, a_lng, b_lat, b_lng):
    p, q = math.radians(a_lat), math.radians(b_lat)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b_lng - a_lng) / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h)))


def areas():
    from .models import Town
    return list(Town.objects.filter(latitude__isnull=False, longitude__isnull=False, radius_km__gt=0))


def town_at(latitude, longitude, towns=None):
    """The town whose area holds this place (the nearest centre when areas meet), or ''."""
    if latitude is None or longitude is None:
        return ''
    near = [(km_between(latitude, longitude, t.latitude, t.longitude), t) for t in (areas() if towns is None else towns)]
    near = [(d, t.name) for d, t in near if d <= float(t.radius_km)]
    return min(near)[1] if near else ''


def is_known(name):
    from .models import Town
    return Town.objects.filter(name__iexact=(name or '').strip()).exists()


def canonical_town(name):
    raw = re.sub(r'\s+', ' ', (name or '').strip())
    if not raw:
        return raw
    from .models import Town
    rows = list(Town.objects.values_list('name', 'villages'))
    key = _key(raw)
    by_key = {_key(n): n for n, _ in rows}
    if key in by_key:
        return by_key[key]
    for n, villages in rows:
        if key and key in {_key(v) for v in villages or []}:
            return n
    # Common Telugu-English endings: Rajampeta / Rajampet, Kadapa / Kadappa.
    for k, n in by_key.items():
        if len(k) >= 4 and (key.startswith(k) or k.startswith(key)) and abs(len(k) - len(key)) <= 2:
            return n
    close = difflib.get_close_matches(key, list(by_key), n=1, cutoff=0.85)
    return by_key[close[0]] if close else raw


def _normalise(sender, instance, **kwargs):
    if getattr(instance, 'town', None):
        instance.town = canonical_town(instance.town)
        lat, lng = getattr(instance, 'latitude', None), getattr(instance, 'longitude', None)
        if lat is not None and lng is not None and not is_known(instance.town):
            try:
                instance.town = town_at(float(lat), float(lng)) or instance.town
            except (TypeError, ValueError):
                pass


def connect():
    from users.models import User
    from vendors.models import Vendor
    pre_save.connect(_normalise, sender=Vendor, dispatch_uid='canonical_town_vendor')
    pre_save.connect(_normalise, sender=User, dispatch_uid='canonical_town_user')
