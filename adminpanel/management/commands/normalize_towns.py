"""Fix town spellings already saved, using the towns on Towns & regions.

Dry run by default: python manage.py normalize_towns [--apply]
"""
from django.core.management.base import BaseCommand

from users.models import User
from vendors.models import Vendor

from adminpanel.towns import canonical_town


class Command(BaseCommand):
    help = "Show (or with --apply, save) the official spelling for shop and user towns."

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **opts):
        changed = 0
        for model in (Vendor, User):
            for obj in model.objects.exclude(town='').exclude(town__isnull=True).only('id', 'town'):
                new = canonical_town(obj.town)
                if new != obj.town:
                    changed += 1
                    self.stdout.write(f"{model.__name__} {obj.id}: {obj.town!r} -> {new!r}")
                    if opts['apply']:
                        model.objects.filter(pk=obj.pk).update(town=new)
        self.stdout.write(f"{changed} town(s) {'fixed' if opts['apply'] else 'would change (dry run)'}.")
