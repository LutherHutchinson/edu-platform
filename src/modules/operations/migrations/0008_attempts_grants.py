from django.db import migrations

GRANT = "GRANT UPDATE (attempts) ON operations_outboxmessage TO edu_app;"
REVOKE = "REVOKE UPDATE (attempts) ON operations_outboxmessage FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("operations", "0007_outbox_attempts")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
