from django.db import migrations

# сумма пишется вместе со статусом готовности
GRANT = "GRANT UPDATE (checksum) ON environments_snapshot TO edu_app;"
REVOKE = "REVOKE UPDATE (checksum) ON environments_snapshot FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("environments", "0019_checksums")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
