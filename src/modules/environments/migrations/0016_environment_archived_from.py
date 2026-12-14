import django.db.models.deletion
from django.db import migrations, models

GRANT = "GRANT UPDATE (archived_from_id) ON environments_environment TO edu_app;"
REVOKE = "REVOKE UPDATE (archived_from_id) ON environments_environment FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("environments", "0015_backfill_last_activity")]
    operations = [
        migrations.AddField(
            "environment",
            "archived_from",
            models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="environments.snapshot"
            ),
        ),
        migrations.RunSQL(GRANT, REVOKE),
    ]
