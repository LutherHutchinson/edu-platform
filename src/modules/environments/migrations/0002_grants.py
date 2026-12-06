from django.db import migrations

# DELETE не выдаётся нигде; шаблоны и поколения неизменяемы, обновляется только состояние среды
GRANT = """
GRANT SELECT ON environments_environmenttemplate TO edu_app;
GRANT SELECT, INSERT ON environments_workspace TO edu_app;
GRANT SELECT, INSERT ON environments_environmentgeneration TO edu_app;
GRANT SELECT, INSERT, UPDATE ON environments_environment TO edu_app;
"""
REVOKE = """
REVOKE SELECT ON environments_environmenttemplate FROM edu_app;
REVOKE SELECT, INSERT ON environments_workspace FROM edu_app;
REVOKE SELECT, INSERT ON environments_environmentgeneration FROM edu_app;
REVOKE SELECT, INSERT, UPDATE ON environments_environment FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("environments", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
