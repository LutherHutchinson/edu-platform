from django.db import migrations

# DELETE не выдаётся; версии и серии неизменяемы, у задания меняется только текущая версия
GRANT = """
GRANT SELECT, INSERT ON assignments_assignmentseries TO edu_app;
GRANT SELECT, INSERT ON assignments_assignmentversion TO edu_app;
GRANT SELECT, INSERT ON assignments_assignment TO edu_app;
GRANT UPDATE (current_version, updated_at) ON assignments_assignment TO edu_app;
"""
REVOKE = """
REVOKE ALL ON assignments_assignmentseries, assignments_assignmentversion, assignments_assignment FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("assignments", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
