from django.db import migrations

# версии срока только добавляются: ни UPDATE, ни DELETE
GRANT = "GRANT SELECT, INSERT ON courses_deadline TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT ON courses_deadline FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("courses", "0007_deadlines")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
