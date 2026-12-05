import pytest
from django.db import connection


def clear_audit():
    # Django flush делает TRUNCATE, который триггер audit запрещает даже владельцу
    with connection.cursor() as cur:
        if "audit_auditevent" in connection.introspection.table_names(cur):
            cur.execute("ALTER TABLE audit_auditevent DISABLE TRIGGER USER")
            cur.execute("TRUNCATE audit_auditevent")
            cur.execute("ALTER TABLE audit_auditevent ENABLE TRIGGER USER")


def clear_identity():
    with connection.cursor() as cur:
        if "identity_user" in connection.introspection.table_names(cur):
            for table in ("identity_roleassignment", "identity_totpdevice", "identity_loginthrottle", "django_session"):
                cur.execute(f"DELETE FROM {table}")
            cur.execute("DELETE FROM identity_user")


@pytest.fixture
def committed(django_db_setup, django_db_blocker):
    """Настоящие транзакции вместо отката теста; таблицы чистятся вручную."""
    with django_db_blocker.unblock():
        yield
        clear_audit()
        clear_identity()
