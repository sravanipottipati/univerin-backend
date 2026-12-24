"""Catalog Manager: only restaurants of their towns and the menus (founder, 24 Dec 2026)."""
from django.db import migrations

NEW = ['catalog.manage', 'restaurants.view']
OLD = ['dashboard.view', 'reports.view', 'catalog.manage', 'restaurants.view']


def forward(apps, schema_editor):
    apps.get_model('adminpanel', 'AdminRole').objects.filter(key='catalog_manager').update(
        permissions=NEW, description='Adds and edits menus of restaurants in assigned towns.')


def back(apps, schema_editor):
    apps.get_model('adminpanel', 'AdminRole').objects.filter(key='catalog_manager').update(permissions=OLD)


class Migration(migrations.Migration):
    dependencies = [('adminpanel', '0015_simulator_approval')]
    operations = [migrations.RunPython(forward, back)]
