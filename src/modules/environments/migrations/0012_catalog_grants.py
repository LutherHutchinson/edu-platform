from django.db import migrations

# каталог пишется один раз и не меняется
GRANT = "GRANT SELECT, INSERT ON environments_environmentcatalog TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT ON environments_environmentcatalog FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("environments", "0011_environment_catalog")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
