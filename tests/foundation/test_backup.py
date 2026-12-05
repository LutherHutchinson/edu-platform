import hashlib
import os
import stat
from uuid import uuid4

import psycopg
import pyotp
import pytest
from django.db import connection, transaction
from helpers import run

from modules.identity import commands
from shared.actor import ActorContext

PASSWORD = "korova-na-lugu-42"
pytestmark = pytest.mark.usefixtures("committed")


def db_backup(*args):
    return run("tools/db_backup.py", *map(str, args))


def connect(dbname, user=None, password=None):
    cfg = connection.settings_dict
    return psycopg.connect(
        host=cfg["HOST"],
        port=cfg["PORT"],
        dbname=dbname,
        user=user or cfg["USER"],
        password=password or cfg["PASSWORD"],
        autocommit=True,
    )


def source():
    return connection.settings_dict["NAME"]


def exists(dbname):
    with connect(source()) as conn:
        return bool(conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [dbname]).fetchone())


def tables(conn):
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").fetchall()
    return [name for (name,) in rows]


def snapshot(dbname):
    """Содержимое всех таблиц и значения последовательностей."""
    with connect(dbname) as conn:
        data = {
            name: sorted(row for (row,) in conn.execute(f'SELECT t::text FROM "{name}" t').fetchall())
            for name in tables(conn)
        }
        sequences = conn.execute("SELECT sequencename, last_value FROM pg_sequences ORDER BY 1").fetchall()
    return data, sequences


@pytest.fixture
def data(committed):
    actor = ActorContext(user_uuid=None, correlation_id=uuid4(), client_addr="10.0.0.1")
    address = f"{uuid4().hex[:12]}@example.test"
    commands.register(actor, address, PASSWORD, "Тестовый Пользователь")
    commands.bootstrap_admin(actor, address)
    secret = commands.enroll_totp(actor, address, PASSWORD).secret
    commands.confirm_totp(actor, address, PASSWORD, pyotp.TOTP(secret).now())
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("INSERT INTO django_session (session_key, session_data, expire_date) VALUES ('k', 'v', now())")


@pytest.fixture
def dump(data, tmp_path):
    path = tmp_path / "platform.dump"
    res = db_backup("backup", path, "--db", source())
    assert res.returncode == 0, res.stderr
    return path


@pytest.fixture
def target():
    names = []

    def make():
        names.append(f"test_restore_{uuid4().hex[:10]}")
        return names[-1]

    yield make
    with connect(source()) as conn:
        for name in names:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def restored(dump, target):
    name = target()
    res = db_backup("restore", dump, "--into", name)
    assert res.returncode == 0, res.stderr
    return name


def checksum_file(path):
    return path.with_name(path.name + ".sha256")


def sign(path):
    checksum_file(path).write_text(hashlib.sha256(path.read_bytes()).hexdigest() + "\n")


def test_backup_is_private_and_not_overwritten(dump):
    for path in (dump, checksum_file(dump)):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = dump.read_bytes()

    res = db_backup("backup", dump, "--db", source())

    assert res.returncode != 0 and "already exists" in res.stderr
    assert dump.read_bytes() == before


def test_failed_backup_leaves_no_files(tmp_path):
    res = db_backup("backup", tmp_path / "x.dump", "--db", "test_no_such_database")

    assert res.returncode != 0
    assert os.listdir(tmp_path) == []


# F-BKP-01
def test_restore_into_new_database_keeps_data(restored):
    original = snapshot(source())

    assert snapshot(restored) == original
    for table in ("identity_user", "identity_roleassignment", "identity_totpdevice", "audit_auditevent"):
        assert original[0][table], table
    res = run("manage.py", "migrate", "--check", env={"POSTGRES_DB": restored, "DJANGO_DB_ROLE": "owner"})
    assert res.returncode == 0, res.stdout + res.stderr


def test_restore_into_existing_empty_database(dump, target):
    name = target()
    with connect(source()) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')

    res = db_backup("restore", dump, "--into", name)

    assert res.returncode == 0, res.stderr
    assert snapshot(name) == snapshot(source())


# F-BKP-02
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_auditevent SET reason = 'forged'",
        "DELETE FROM audit_auditevent",
        "TRUNCATE audit_auditevent",
        "ALTER TABLE audit_auditevent DISABLE TRIGGER ALL",
        "DROP TRIGGER audit_no_change ON audit_auditevent",
        "DROP TABLE audit_auditevent",
        "SET session_replication_role = replica",
        "SET ROLE edu",
    ],
)
def test_restored_history_is_protected_from_app(restored, statement):
    with connect(restored, "edu_app", os.environ["POSTGRES_APP_PASSWORD"]) as conn:
        assert conn.execute("SELECT count(*) FROM audit_auditevent").fetchone()[0] > 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)


def test_restored_triggers_and_grants(restored):
    with connect(restored) as owner:
        for statement in (
            "UPDATE audit_auditevent SET reason = 'forged'",
            "DELETE FROM audit_auditevent",
            "TRUNCATE audit_auditevent",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
                owner.execute(statement)
    with connect(restored, "edu_app", os.environ["POSTGRES_APP_PASSWORD"]) as app:
        app.execute(
            "INSERT INTO audit_auditevent (uuid, actor_uuid, action, object_type, object_uuid, reason, data)"
            " VALUES (gen_random_uuid(), NULL, 'a', 'user', gen_random_uuid(), 'r', '{}')"
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("DELETE FROM identity_user")


# F-BKP-03
def truncate(path):
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])


def flip_byte(path):
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    path.write_bytes(raw)


def drop_checksum(path):
    checksum_file(path).unlink()


@pytest.mark.parametrize("damage", [truncate, flip_byte, drop_checksum])
def test_damaged_backup_is_rejected_before_the_database(dump, target, damage):
    working = snapshot(source())
    damage(dump)
    name = target()

    res = db_backup("restore", dump, "--into", name)

    assert res.returncode != 0 and "checksum" in res.stderr
    assert not exists(name)
    assert snapshot(source()) == working


def garbage(path):
    path.write_bytes(b"not a dump" * 100)


@pytest.mark.parametrize("damage", [garbage, truncate])
def test_failed_restore_leaves_target_empty(dump, target, damage):
    working = snapshot(source())
    damage(dump)
    sign(dump)
    name = target()

    res = db_backup("restore", dump, "--into", name)

    assert res.returncode != 0
    with connect(name) as conn:
        assert tables(conn) == []
    assert snapshot(source()) == working


def test_restore_error_does_not_print_data(dump, target):
    truncate(dump)
    sign(dump)

    res = db_backup("restore", dump, "--into", target())

    assert "example.test" not in res.stdout + res.stderr


# F-BKP-04
@pytest.mark.parametrize(
    "setup",
    [
        "CREATE TABLE keep (x int); INSERT INTO keep VALUES (1)",
        "CREATE SCHEMA other",
        "CREATE FUNCTION keep() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE TYPE mood AS ENUM ('ok')",
        "ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO edu_app",
        "SELECT lo_create(0)",
    ],
)
def test_non_empty_target_is_refused(dump, target, setup):
    name = target()
    with connect(source()) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    with connect(name) as conn:
        conn.execute(setup)
        before = tables(conn)

    res = db_backup("restore", dump, "--into", name)

    assert res.returncode != 0 and "not empty" in res.stderr
    with connect(name) as conn:
        assert tables(conn) == before


def test_restore_reports_weakened_audit_protection(data, tmp_path, target):
    path = tmp_path / "weak.dump"
    with connection.cursor() as cur:
        cur.execute("GRANT UPDATE ON audit_auditevent TO edu_app")
    try:
        assert db_backup("backup", path, "--db", source()).returncode == 0
    finally:
        with connection.cursor() as cur:
            cur.execute("REVOKE UPDATE ON audit_auditevent FROM edu_app")

    res = db_backup("restore", path, "--into", target())

    assert res.returncode != 0 and "audit protection" in res.stderr


def test_working_database_is_refused(dump):
    working = snapshot(source())

    res = db_backup("restore", dump, "--into", source())

    assert res.returncode != 0 and "not empty" in res.stderr
    assert snapshot(source()) == working


@pytest.mark.parametrize("name", ["Bad-Name", "x; DROP DATABASE edu", "-h", "a" * 64])
def test_target_name_is_validated(dump, name):
    res = db_backup("restore", dump, f"--into={name}")

    assert res.returncode != 0 and "invalid database name" in res.stderr
