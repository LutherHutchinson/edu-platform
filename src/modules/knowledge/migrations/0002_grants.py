from django.db import migrations

# версии только дописываются, у материала меняется лишь текущая версия
GRANT = """
GRANT SELECT, INSERT ON knowledge_lectureversion, knowledge_referencearticleversion TO edu_app;
GRANT SELECT, INSERT ON knowledge_lecture, knowledge_referencearticle TO edu_app;
GRANT UPDATE (current_version, updated_at) ON knowledge_lecture, knowledge_referencearticle TO edu_app;
"""
REVOKE = """
REVOKE ALL ON knowledge_lecture, knowledge_lectureversion, knowledge_referencearticle,
    knowledge_referencearticleversion FROM edu_app;
"""


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0001_initial")]
    operations = [migrations.RunSQL(GRANT, REVOKE)]
