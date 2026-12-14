from django.db import migrations

GRANT = """
GRANT INSERT ON environments_environmenttemplate TO edu_app;
GRANT SELECT, INSERT ON environments_templatecheck TO edu_app;
GRANT UPDATE (status, run, error, line, updated_at) ON environments_templatecheck TO edu_app;
"""
REVOKE = """
REVOKE INSERT ON environments_environmenttemplate FROM edu_app;
REVOKE ALL ON environments_templatecheck FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("environments", "0013_templatecheck")]

    operations = [migrations.RunSQL(GRANT, REVOKE)]
