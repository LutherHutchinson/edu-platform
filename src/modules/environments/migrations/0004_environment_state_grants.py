from django.db import migrations

# UPDATE только на колонки состояния: шаблон, движок и владелец среды приложением не меняются
GRANT = """
REVOKE UPDATE ON environments_environment FROM edu_app;
GRANT UPDATE (status, current_generation, version, updated_at, last_activity_at)
ON environments_environment TO edu_app;
"""
REVOKE = """
REVOKE UPDATE (status, current_generation, version, updated_at, last_activity_at)
ON environments_environment FROM edu_app;
GRANT UPDATE ON environments_environment TO edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("environments", "0003_generation_uuid")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
