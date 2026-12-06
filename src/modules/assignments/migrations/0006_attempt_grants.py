from django.db import migrations

# FOR UPDATE по попытке требует UPDATE; менять разрешено только состояние
GRANT = """
GRANT SELECT, INSERT ON assignments_attempt TO edu_app;
GRANT UPDATE (status, updated_at) ON assignments_attempt TO edu_app;
GRANT SELECT, INSERT ON assignments_attemptanswer TO edu_app;
GRANT UPDATE (content, revision, updated_at) ON assignments_attemptanswer TO edu_app;
"""
REVOKE = "REVOKE ALL ON assignments_attempt, assignments_attemptanswer FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("assignments", "0005_attempt_attemptanswer")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
