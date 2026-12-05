from django.db import migrations

TABLES = "courses_invitecode, courses_joinrequest, courses_enrollment"

# DELETE не выдаётся: коды, решения и зачисления не удаляются
GRANT = f"GRANT SELECT, INSERT, UPDATE ON {TABLES} TO edu_app;"
REVOKE = f"REVOKE SELECT, INSERT, UPDATE ON {TABLES} FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("courses", "0003_invites")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
