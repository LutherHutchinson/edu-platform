from django.db import migrations

# DELETE не выдаётся: правила доступности только меняются по версии
GRANT = "GRANT SELECT, INSERT, UPDATE ON courses_availabilityrule TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT, UPDATE ON courses_availabilityrule FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("courses", "0005_availability")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
