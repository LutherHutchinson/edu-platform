from django.db import migrations

# права закрывают изменение для edu_app, триггер держит историю и при ошибочно выданных правах
PROTECT = """
CREATE FUNCTION audit_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit events are append-only' USING ERRCODE = 'insufficient_privilege';
END
$$;
CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON audit_auditevent
    FOR EACH ROW EXECUTE FUNCTION audit_reject_change();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_auditevent
    FOR EACH STATEMENT EXECUTE FUNCTION audit_reject_change();
GRANT SELECT, INSERT ON audit_auditevent TO edu_app;
-- runserver читает список применённых миграций
GRANT SELECT ON django_migrations TO edu_app;
"""

UNPROTECT = """
REVOKE SELECT ON django_migrations FROM edu_app;
REVOKE SELECT, INSERT ON audit_auditevent FROM edu_app;
DROP TRIGGER audit_no_truncate ON audit_auditevent;
DROP TRIGGER audit_no_change ON audit_auditevent;
DROP FUNCTION audit_reject_change();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunSQL(PROTECT, UNPROTECT)]
