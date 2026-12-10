from django.db import migrations

GRANT = "GRANT UPDATE (subject, topic) ON knowledge_referencearticle TO edu_app;"
REVOKE = "REVOKE UPDATE (subject, topic) ON knowledge_referencearticle FROM edu_app;"


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0005_article_subject")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
