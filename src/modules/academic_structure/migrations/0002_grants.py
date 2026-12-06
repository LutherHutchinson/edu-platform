from django.db import migrations

TABLES = "academic_structure_group, academic_structure_groupmembership"

# DELETE не выдаётся: история членства не удаляется
GRANT = f"GRANT SELECT, INSERT, UPDATE ON {TABLES} TO edu_app;"
REVOKE = f"REVOKE SELECT, INSERT, UPDATE ON {TABLES} FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("academic_structure", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
