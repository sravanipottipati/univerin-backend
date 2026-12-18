"""Town and Regional Admins can manage menus (founder, 18 Dec 2026)."""
from django.db import migrations

ROLES = ('regional_admin', 'town_admin')


def allow(apps, schema_editor):
    for role in apps.get_model('adminpanel', 'AdminRole').objects.filter(key__in=ROLES):
        if 'catalog.manage' not in role.permissions:
            role.permissions = [*role.permissions, 'catalog.manage']
            role.save(update_fields=['permissions'])


def undo(apps, schema_editor):
    for role in apps.get_model('adminpanel', 'AdminRole').objects.filter(key__in=ROLES):
        role.permissions = [p for p in role.permissions if p != 'catalog.manage']
        role.save(update_fields=['permissions'])


class Migration(migrations.Migration):
    dependencies = [('adminpanel', '0009_model_a')]
    operations = [migrations.RunPython(allow, undo)]
