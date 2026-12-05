from django.db import migrations

TABLES = (
    "courses_coursedefinition, courses_courserelease, courses_courseoffering, "
    "courses_offeringgroup, courses_courseteacherassignment"
)

# DELETE не выдаётся: учебная структура и назначения не удаляются
GRANT = f"GRANT SELECT, INSERT, UPDATE ON {TABLES} TO edu_app;"
REVOKE = f"REVOKE SELECT, INSERT, UPDATE ON {TABLES} FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("courses", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
