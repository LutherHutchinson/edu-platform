from django.db import migrations

# DELETE не выдаётся: использованные и закрытые токены остаются как след выдачи
GRANT = "GRANT SELECT, INSERT, UPDATE ON identity_passwordresettoken TO edu_app;"
REVOKE = "REVOKE SELECT, INSERT, UPDATE ON identity_passwordresettoken FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("identity", "0003_password_reset")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
