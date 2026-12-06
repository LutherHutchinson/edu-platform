from django.db import migrations

# политика только дописывается, как сроки
GRANT = "GRANT SELECT, INSERT ON assignments_latepolicyversion TO edu_app;"
REVOKE = "REVOKE ALL ON assignments_latepolicyversion FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("assignments", "0003_latepolicyversion")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
