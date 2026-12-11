"""Seed the built-in roles, and on PostgreSQL stop UPDATE/DELETE on the audit log."""
from django.db import migrations

GUARD = """
CREATE OR REPLACE FUNCTION adminpanel_auditlog_readonly() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'adminpanel_auditlog is append-only';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS adminpanel_auditlog_no_change ON adminpanel_auditlog;
CREATE TRIGGER adminpanel_auditlog_no_change
  BEFORE UPDATE OR DELETE ON adminpanel_auditlog
  FOR EACH ROW EXECUTE FUNCTION adminpanel_auditlog_readonly();
"""
UNGUARD = """
DROP TRIGGER IF EXISTS adminpanel_auditlog_no_change ON adminpanel_auditlog;
DROP FUNCTION IF EXISTS adminpanel_auditlog_readonly();
"""


def seed_roles(apps, schema_editor):
    from adminpanel.permissions_catalog import ROLES
    AdminRole = apps.get_model('adminpanel', 'AdminRole')
    for key, name, level, perms, desc in ROLES:
        AdminRole.objects.update_or_create(key=key, defaults=dict(
            name=name, level=level, permissions=perms, description=desc, is_system=True))


def guard(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(GUARD)


def unguard(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(UNGUARD)


class Migration(migrations.Migration):
    dependencies = [('adminpanel', '0001_initial')]
    operations = [
        migrations.RunPython(seed_roles, migrations.RunPython.noop),
        migrations.RunPython(guard, unguard),
    ]
