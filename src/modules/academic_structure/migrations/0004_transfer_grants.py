from django.db import migrations

# только SELECT и INSERT: запись перевода не меняется и не удаляется
GRANT = "GRANT SELECT, INSERT ON academic_structure_studenttransfer TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT ON academic_structure_studenttransfer FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("academic_structure", "0003_student_transfer")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
