from django.db import migrations

GRANT = "GRANT UPDATE (frozen_by, frozen_at) ON environments_environment TO edu_app;"
REVOKE = "REVOKE UPDATE (frozen_by, frozen_at) ON environments_environment FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("environments", "0005_environment_frozen_at_environment_frozen_by")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
