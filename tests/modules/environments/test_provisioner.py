"""Порт Provisioner на настоящем учебном кластере PostgreSQL (WORK-M1A-012, срез 1)."""

import secrets

import psycopg
import pytest
from django.conf import settings
from psycopg import sql

from modules.environments.provisioner import PostgresProvisioner, role_password

SCRIPT = "CREATE TABLE field (id int PRIMARY KEY, name text); INSERT INTO field VALUES (1, 'north');"


@pytest.fixture
def prov():
    return PostgresProvisioner()


@pytest.fixture
def made(prov):
    """Создаёт среды и убирает их после теста: кластер общий для всех прогонов."""
    names = []

    def make(script=SCRIPT):
        name = f"env_{secrets.token_hex(8)}"
        names.append(name)
        prov.create(name, script)
        return name

    yield make
    for name in names:
        prov.drop(name)


def connect_as(name, db=None, **kw):
    cfg = settings.LEARNING_DB
    return psycopg.connect(
        dbname=db or name,
        user=name,
        password=role_password(name),
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        autocommit=True,
        **kw,
    )


# F-ENV-01
def test_create_builds_a_ready_database_from_the_script(prov, made):
    name = made()

    assert prov.ready(name)
    with connect_as(name) as conn:
        assert conn.execute("SELECT name FROM field").fetchone() == ("north",)
        owner = conn.execute("SELECT tableowner FROM pg_tables WHERE tablename = 'field'").fetchone()
    assert owner == (name,)


def test_unknown_database_is_not_ready(prov):
    assert prov.ready(f"env_{secrets.token_hex(8)}") is False


# F-ENV-09
def test_failed_script_leaves_the_database_not_ready_and_retry_is_safe(prov, made):
    name = f"env_{secrets.token_hex(8)}"
    try:
        with pytest.raises(psycopg.Error):
            prov.create(name, "CREATE TABLE broken (")
        assert prov.ready(name) is False

        prov.create(name, SCRIPT)

        assert prov.ready(name)
        with connect_as(name) as conn:
            assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)
    finally:
        prov.drop(name)


def test_create_twice_gives_one_clean_database(prov, made):
    name = made()
    with connect_as(name) as conn:
        conn.execute("INSERT INTO field VALUES (2, 'south')")

    prov.create(name, SCRIPT)

    with connect_as(name) as conn:
        assert conn.execute("SELECT count(*) FROM field").fetchone() == (1,)


def test_drop_removes_database_and_role_even_with_live_connection(prov, made):
    name = made()
    live = connect_as(name)

    prov.drop(name)

    assert prov.ready(name) is False
    with prov.control() as conn:
        role = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone()
    assert role is None
    live.close()


def test_drop_of_a_missing_database_is_a_noop(prov):
    prov.drop(f"env_{secrets.token_hex(8)}")


@pytest.mark.parametrize(
    "bad", ["", "postgres", "env_", "env_XYZ", "env_0123456789abcdef;", 'env_"x"', "ENV_0123456789abcdef"]
)
def test_names_outside_the_pattern_are_refused(prov, bad):
    for call in (
        lambda: prov.create(bad, SCRIPT),
        lambda: prov.drop(bad),
        lambda: prov.ready(bad),
        lambda: role_password(bad),
    ):
        with pytest.raises(ValueError):
            call()


# F-ENV-10
def test_role_cannot_enter_another_environment_database(made):
    first, second = made(), made()

    with pytest.raises(psycopg.OperationalError):
        connect_as(first, db=second)


@pytest.mark.parametrize("db", ["postgres", "template1", "template0"])
def test_role_cannot_enter_service_databases(made, db):
    name = made()

    with pytest.raises(psycopg.OperationalError):
        connect_as(name, db=db)


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE ROLE intruder",
        "CREATE DATABASE intruder",
        "ALTER ROLE {role} SUPERUSER",
        "SELECT pg_read_file('/etc/passwd')",
        "COPY (SELECT 1) TO '/tmp/leak.txt'",
        "CREATE EXTENSION file_fdw",
        "SELECT lo_import('/etc/passwd')",
        "COPY pg_class FROM PROGRAM 'id'",
        "SET ROLE provisioner",
        "COMMENT ON ROLE {role} IS 'x'",
    ],
)
def test_role_cannot_escape_its_database(made, statement):
    name = made()

    with connect_as(name) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(sql.SQL(statement).format(role=sql.Identifier(name)))


def test_role_has_no_dangerous_attributes_and_limits(made, prov):
    name = made()

    with prov.control() as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolconnlimit, rolconfig"
            " FROM pg_roles WHERE rolname = %s",
            [name],
        ).fetchone()

    assert row[:5] == (False, False, False, False, False)
    assert row[5] == 3
    assert any(c.startswith("temp_file_limit=") for c in row[6])


def test_provisioner_account_is_not_a_superuser(prov):
    with prov.control() as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user"
        ).fetchone()

    assert row == (False, True, True)


def test_environment_role_cannot_log_in_to_the_platform_database(made):
    name = made()
    platform = settings.DATABASES["default"]

    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(
            dbname=platform["NAME"],
            user=name,
            password=role_password(name),
            host=platform["HOST"],
            port=platform["PORT"],
            connect_timeout=5,
        )


# роль среды получает пароль без хранения
def test_role_password_is_stable_per_database_and_depends_on_the_key(settings):
    a, b = f"env_{secrets.token_hex(8)}", f"env_{secrets.token_hex(8)}"

    first = role_password(a)
    assert first == role_password(a)
    assert first != role_password(b)
    assert len(first) >= 32
    settings.LEARNING_ROLE_KEY = "another-key"
    assert role_password(a) != first


# скрипт шаблона выполняется под самой ролью среды: возможностей provisioner у него нет
@pytest.mark.parametrize(
    "script",
    [
        "RESET ROLE; CREATE ROLE intruder;",
        "RESET ROLE; CREATE DATABASE intruder;",
        "SET ROLE provisioner;",
        "SELECT pg_read_file('/etc/passwd');",
    ],
)
def test_init_script_has_no_provisioner_privileges(prov, script):
    name = f"env_{secrets.token_hex(8)}"
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            prov.create(name, script)
        assert prov.ready(name) is False
    finally:
        prov.drop(name)


# владелец базы не может снять отметку готовности: она на роли, а не на базе
def test_student_cannot_reset_the_ready_mark(prov, made):
    name = made()

    with connect_as(name) as conn:
        conn.execute(sql.SQL("COMMENT ON DATABASE {} IS ''").format(sql.Identifier(name)))

    assert prov.ready(name) is True


def test_control_connections_have_a_statement_timeout(prov):
    with prov.control() as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()[0] != "0"
