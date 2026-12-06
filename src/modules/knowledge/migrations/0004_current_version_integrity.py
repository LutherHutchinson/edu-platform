from django.db import migrations

# текущая версия должна существовать и не уходит назад; edu_app обновляет её колоночным правом
FORWARD = """
ALTER TABLE knowledge_lecture ADD CONSTRAINT knowledge_lecture_current_version_exists
    FOREIGN KEY (id, current_version) REFERENCES knowledge_lectureversion (lecture_id, number);
ALTER TABLE knowledge_referencearticle ADD CONSTRAINT knowledge_article_current_version_exists
    FOREIGN KEY (id, current_version) REFERENCES knowledge_referencearticleversion (article_id, number);

CREATE FUNCTION knowledge_forbid_version_rollback() RETURNS trigger AS $$
BEGIN
    IF NEW.current_version IS NOT NULL AND OLD.current_version IS NOT NULL
       AND NEW.current_version < OLD.current_version THEN
        RAISE EXCEPTION 'current_version must not decrease';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER knowledge_lecture_no_rollback BEFORE UPDATE OF current_version ON knowledge_lecture
    FOR EACH ROW EXECUTE FUNCTION knowledge_forbid_version_rollback();
CREATE TRIGGER knowledge_article_no_rollback BEFORE UPDATE OF current_version ON knowledge_referencearticle
    FOR EACH ROW EXECUTE FUNCTION knowledge_forbid_version_rollback();
"""
BACKWARD = """
DROP TRIGGER knowledge_article_no_rollback ON knowledge_referencearticle;
DROP TRIGGER knowledge_lecture_no_rollback ON knowledge_lecture;
DROP FUNCTION knowledge_forbid_version_rollback();
ALTER TABLE knowledge_referencearticle DROP CONSTRAINT knowledge_article_current_version_exists;
ALTER TABLE knowledge_lecture DROP CONSTRAINT knowledge_lecture_current_version_exists;
"""


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0003_format_checks")]
    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
