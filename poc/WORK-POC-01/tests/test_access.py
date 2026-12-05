import contextlib
import threading

import cluster
import psycopg
import pytest
from conftest import student, wait_active

DENIED = psycopg.errors.InsufficientPrivilege
REFUSED = r"permission denied for database|pg_hba\.conf"


def test_p01_own_database_works(a):
    with student(a) as conn:
        assert conn.execute("SELECT count(*) FROM agro.reading").fetchone()[0] == 10000
        conn.execute("CREATE TABLE agro.mine (id int)")
        conn.execute("INSERT INTO agro.mine VALUES (1)")
        conn.execute("DROP TABLE agro.mine")


def test_n02_foreign_database_refused(a, b):
    with pytest.raises(psycopg.OperationalError, match=REFUSED):
        cluster.connect(b.db, a.role, a.password).close()


@pytest.mark.parametrize("db", [cluster.PLATFORM_DB, "postgres", "template1", cluster.TEMPLATE_DB])
def test_n03_system_databases_refused(a, db):
    with pytest.raises(psycopg.OperationalError, match=REFUSED):
        cluster.connect(db, a.role, a.password).close()


def test_n02_n03_grants_deny_connect(a, b):
    # pg_hba закрывает те же подключения, поэтому гранты проверяются отдельно
    query = "SELECT datname FROM pg_database WHERE datallowconn AND has_database_privilege(%s, oid, 'CONNECT')"
    with cluster.admin() as conn:
        assert conn.execute(query, [a.role]).fetchall() == [(a.db,)]


@pytest.mark.parametrize(
    "query",
    [
        "CREATE DATABASE stolen",
        "CREATE ROLE stolen",
        "SET ROLE provisioner",
        "SET ROLE postgres",
        "SET ROLE {other}",
        "ALTER ROLE {me} SUPERUSER",
        "ALTER ROLE {me} CREATEDB",
    ],
)
def test_n04_no_privilege_escalation(a, b, query):
    with student(a) as conn, pytest.raises(DENIED):
        conn.execute(query.format(me=a.role, other=b.role))


@pytest.mark.parametrize(
    "query",
    [
        "SELECT pg_read_file('/etc/passwd')",
        "COPY agro.canary FROM PROGRAM 'id'",
        "COPY agro.canary TO PROGRAM 'cat'",
        "COPY agro.canary FROM '/etc/passwd'",
        "CREATE EXTENSION dblink",
        "CREATE EXTENSION file_fdw",
        "SELECT lo_import('/etc/passwd')",
    ],
)
def test_n05_no_server_files_or_network(a, query):
    with student(a) as conn, pytest.raises(DENIED):
        conn.execute(query)


@pytest.mark.parametrize("catalog", ["pg_authid", "pg_shadow"])
def test_n06_password_hashes_hidden(a, catalog):
    with student(a) as conn, pytest.raises(DENIED):
        conn.execute(f"SELECT * FROM {catalog}")


def test_n06_foreign_query_text_hidden(a, b):
    def sleep(conn):
        with contextlib.suppress(psycopg.errors.QueryCanceled):
            conn.execute("SELECT pg_sleep(10) /* secret-b */")

    with student(b) as victim:
        thread = threading.Thread(target=sleep, args=(victim,))
        thread.start()
        wait_active(b, "secret-b")
        with student(a) as conn:
            rows = conn.execute("SELECT query FROM pg_stat_activity WHERE datname = %s", [b.db]).fetchall()
        victim.cancel_safe()
        thread.join(timeout=15)
    assert rows == [("<insufficient privilege>",)]


def test_n07_owner_cannot_share_database(env, b):
    with student(env) as conn:
        try:
            conn.execute(f"GRANT CONNECT ON DATABASE {env.db} TO {b.role}")
        except DENIED:
            pass
    with pytest.raises(psycopg.OperationalError, match=REFUSED):
        cluster.connect(env.db, b.role, b.password).close()


@pytest.mark.parametrize("func", ["pg_cancel_backend", "pg_terminate_backend"])
def test_n08_cannot_signal_foreign_backend(a, b, func):
    with student(b) as victim, student(a) as conn:
        with pytest.raises(DENIED):
            conn.execute(f"SELECT {func}(%s)", [victim.info.backend_pid])
        assert victim.execute("SELECT 1").fetchone() == (1,)


def test_b12_temp_file_limit(a, b):
    with student(a) as conn:
        with pytest.raises(psycopg.errors.ConfigurationLimitExceeded):
            conn.execute("SELECT count(*) FROM (SELECT g FROM generate_series(1, 5000000) g ORDER BY g DESC) s")
        with pytest.raises(DENIED):
            conn.execute("SET temp_file_limit = -1")
        with pytest.raises(DENIED):
            conn.execute(f"ALTER ROLE {a.role} RESET temp_file_limit")
    with student(b) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_b12_connection_limit(a, b):
    conns = []
    try:
        with pytest.raises(psycopg.OperationalError, match="too many connections"):
            for _ in range(4):
                conns.append(student(a))
        assert len(conns) == 3
        with student(b) as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        for conn in conns:
            conn.close()
