from django.db import migrations

# готовый, неудавшийся и брошенный снимок не меняет состояние и размер: защита не только кодом, но и базой
CREATE = """
CREATE FUNCTION environments_snapshot_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('ready', 'failed', 'abandoned')
        AND (NEW.status IS DISTINCT FROM OLD.status OR NEW.size IS DISTINCT FROM OLD.size) THEN
        RAISE EXCEPTION 'snapshot state is final';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER environments_snapshot_final BEFORE UPDATE ON environments_snapshot
    FOR EACH ROW EXECUTE FUNCTION environments_snapshot_final();
"""
DROP = """
DROP TRIGGER environments_snapshot_final ON environments_snapshot;
DROP FUNCTION environments_snapshot_final();
"""


class Migration(migrations.Migration):
    dependencies = [("environments", "0009_remove_snapshot_snapshot_token_unique_and_more")]
    operations = [migrations.RunSQL(CREATE, DROP)]
