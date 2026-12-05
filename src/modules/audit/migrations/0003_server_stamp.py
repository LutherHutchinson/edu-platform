from django.db import migrations

# INSERT позволяет задать id и время, а значит подделать прошлое и занять номера будущих событий;
# SECURITY DEFINER нужен, потому что прав на последовательность у edu_app нет
STAMP = """
CREATE FUNCTION audit_stamp() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    NEW.id := nextval(pg_get_serial_sequence('public.audit_auditevent', 'id'));
    NEW.created_at := statement_timestamp();
    NEW.occurred_at := statement_timestamp();
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION audit_stamp() FROM PUBLIC;
CREATE TRIGGER audit_server_stamp BEFORE INSERT ON audit_auditevent
    FOR EACH ROW EXECUTE FUNCTION audit_stamp();
"""

UNSTAMP = """
DROP TRIGGER audit_server_stamp ON audit_auditevent;
DROP FUNCTION audit_stamp();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0002_append_only")]
    operations = [migrations.RunSQL(STAMP, UNSTAMP)]
