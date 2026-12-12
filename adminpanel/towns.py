"""One spelling per town (founder, 11 Dec 2026).

Shops and delivery partners type or auto-detect their town, so the same town
can arrive as "Rajampeta", "rajampet " or "Rajampet". When the text is close
to a town set up on Towns & regions, it is saved with that town's spelling,
so admin scopes and reports count it in the right town. Unknown towns are
kept as typed (only trimmed), so nothing is lost.
"""
import difflib
import re

from django.db.models.signals import pre_save


def _key(name):
    return re.sub(r'[^a-z]', '', (name or '').lower())


def canonical_town(name):
    raw = re.sub(r'\s+', ' ', (name or '').strip())
    if not raw:
        return raw
    from .models import Town
    names = list(Town.objects.values_list('name', flat=True))
    key = _key(raw)
    by_key = {_key(n): n for n in names}
    if key in by_key:
        return by_key[key]
    # Common Telugu-English endings: Rajampeta / Rajampet, Kadapa / Kadappa.
    for k, n in by_key.items():
        if len(k) >= 4 and (key.startswith(k) or k.startswith(key)) and abs(len(k) - len(key)) <= 2:
            return n
    close = difflib.get_close_matches(key, list(by_key), n=1, cutoff=0.85)
    return by_key[close[0]] if close else raw


def _normalise(sender, instance, **kwargs):
    if getattr(instance, 'town', None):
        instance.town = canonical_town(instance.town)


def connect():
    from users.models import User
    from vendors.models import Vendor
    pre_save.connect(_normalise, sender=Vendor, dispatch_uid='canonical_town_vendor')
    pre_save.connect(_normalise, sender=User, dispatch_uid='canonical_town_user')
