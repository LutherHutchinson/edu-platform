from django.db import migrations

GRANT = "GRANT UPDATE (submit_terms) ON assignments_attempt TO edu_app;"
REVOKE = "REVOKE UPDATE (submit_terms) ON assignments_attempt FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("assignments", "0011_submission_enrollment")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
