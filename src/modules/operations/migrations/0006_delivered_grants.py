from django.db import migrations

GRANT = "GRANT UPDATE (delivered_at) ON operations_outboxmessage TO edu_app;"
REVOKE = "REVOKE UPDATE (delivered_at) ON operations_outboxmessage FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("operations", "0005_outbox_delivered")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
