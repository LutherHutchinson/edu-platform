from django.db import migrations

GRANT = """
GRANT SELECT, INSERT ON environments_snapshot TO edu_app;
GRANT UPDATE (status, size, updated_at) ON environments_snapshot TO edu_app;
"""
REVOKE = "REVOKE ALL ON environments_snapshot FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("environments", "0007_snapshot_environmentgeneration_restored_from_and_more")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
