from django.db import migrations

TABLES = "identity_user, identity_roleassignment, identity_totpdevice, identity_loginthrottle"

# DELETE только у сессий: учётные записи и роли не удаляются
GRANT = f"""
GRANT SELECT, INSERT, UPDATE ON {TABLES} TO edu_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO edu_app;
"""

REVOKE = f"""
REVOKE SELECT, INSERT, UPDATE ON {TABLES} FROM edu_app;
REVOKE SELECT, INSERT, UPDATE, DELETE ON django_session FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("identity", "0001_initial"), ("sessions", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
