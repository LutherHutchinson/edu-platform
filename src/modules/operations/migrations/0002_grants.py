from django.db import migrations

# DELETE не выдаётся: операция живёт в состоянии, а не удаляется
GRANT = "GRANT SELECT, INSERT, UPDATE ON operations_operation TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT, UPDATE ON operations_operation FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("operations", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
