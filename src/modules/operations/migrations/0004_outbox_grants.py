from django.db import migrations

# у outbox меняется только published_at, у inbox ничего; DELETE не выдаётся
GRANT = """
GRANT SELECT, INSERT ON operations_outboxmessage TO edu_app;
GRANT UPDATE (published_at) ON operations_outboxmessage TO edu_app;
GRANT SELECT, INSERT ON operations_inboxmessage TO edu_app;
"""
REVOKE = """
REVOKE SELECT, INSERT, UPDATE ON operations_outboxmessage FROM edu_app;
REVOKE SELECT, INSERT ON operations_inboxmessage FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("operations", "0003_outbox_inbox")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
