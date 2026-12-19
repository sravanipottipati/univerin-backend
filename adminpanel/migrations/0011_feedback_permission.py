"""Town and Regional Admins see the feedback of their towns (founder, 18 Dec 2026)."""
from django.db import migrations

ROLES = ('regional_admin', 'town_admin')


def allow(apps, schema_editor):
    for role in apps.get_model('adminpanel', 'AdminRole').objects.filter(key__in=ROLES):
        if 'feedback.view' not in role.permissions:
            role.permissions = [*role.permissions, 'feedback.view']
            role.save(update_fields=['permissions'])


def undo(apps, schema_editor):
    for role in apps.get_model('adminpanel', 'AdminRole').objects.filter(key__in=ROLES):
        role.permissions = [p for p in role.permissions if p != 'feedback.view']
        role.save(update_fields=['permissions'])


class Migration(migrations.Migration):
    dependencies = [('adminpanel', '0010_town_admin_menus')]
    operations = [migrations.RunPython(allow, undo)]
