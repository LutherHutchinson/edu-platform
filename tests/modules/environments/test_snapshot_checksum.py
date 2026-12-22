"""WORK-M1B-004, срез 8: контрольная сумма снимков проекта, критерии C1-C6"""

from uuid import uuid4

import psycopg
import pytest
from cluster_support import clean_cluster, connect_as, db_of, prov, run_provision  # noqa: F401
from django.db import connection, transaction
from env_support import make_template, offering, student

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.exceptions import SnapshotDamaged, Unavailable
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.operations import worker
from modules.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

SHOP = (
    "CREATE TABLE t (id serial PRIMARY KEY, v text DEFAULT 'a')",
    "INSERT INTO t (v) SELECT 'row ' || g FROM generate_series(1, 500) g",
    "CREATE FUNCTION twice(x int) RETURNS int LANGUAGE sql AS 'SELECT x * 2'",
    "CREATE VIEW big AS SELECT * FROM t WHERE id > 10",
)
FAIL = "CREATE FUNCTION boom() RETURNS int LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN RAISE 'student code'; END $$"
# всё, что могло бы выполнить код студента или изменить вид данных после удаления роли
TRICKY = (
    "CREATE TYPE mood AS ENUM ('ok', 'bad')",
    "CREATE DOMAIN small AS int CHECK (VALUE < 10)",
    "CREATE TABLE a (m mood, s small, r regrole, d date, n numeric, j jsonb)",
    "INSERT INTO a VALUES ('ok', 1, current_user::regrole, now(), 1.50, '{\"b\": 1}')",
    "CREATE TABLE gen (id int, broken int GENERATED ALWAYS AS (1 / id) VIRTUAL)",
    "INSERT INTO gen (id) VALUES (0)",
    "CREATE TABLE parts (id int) PARTITION BY RANGE (id)",
    "CREATE TABLE parts_1 PARTITION OF parts FOR VALUES FROM (0) TO (100)",
    "INSERT INTO parts VALUES (1), (2)",
    "CREATE TABLE rights AS SELECT datname, datacl FROM pg_database WHERE datname = current_database()",
    "GRANT SELECT ON a TO PUBLIC",
    "CREATE TABLE classes AS SELECT relname, relacl FROM pg_class",
    "CREATE MATERIALIZED VIEW mv AS SELECT * FROM a",
    "CREATE MATERIALIZED VIEW empty_mv AS SELECT * FROM a WITH NO DATA",
    "CREATE SEQUENCE hidden",
    'CREATE SCHEMA "Other ""one"""',
    'CREATE TABLE "Other ""one"""."a;b" (id int)',
    "SELECT lo_from_bytea(0, 'large')",
    "CREATE TABLE guarded (id int)",
    "INSERT INTO guarded VALUES (1)",
    FAIL,
    "CREATE VIEW exploding AS SELECT boom() AS x",
    "CREATE POLICY p ON guarded USING (boom() = 1)",
    "ALTER TABLE guarded ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE guarded FORCE ROW LEVEL SECURITY",
    "REVOKE ALL ON guarded FROM current_user",
    "ALTER TABLE a ADD COLUMN extra int DEFAULT 5",
    "ALTER TABLE a ADD COLUMN who regrole DEFAULT current_user::regrole",
    "CREATE SCHEMA closed",
    "CREATE TABLE closed.t AS SELECT 1 AS id",
    "REVOKE ALL ON SCHEMA closed FROM current_user",
    "REVOKE ALL ON SEQUENCE hidden FROM current_user",
)


def sql(ref, *statements):
    with connect_as(db_of(ref)) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else None
        return out


def ready_project(*statements):
    _, who = student()
    ref = commands.open_project_environment(who, offering(), uuid4(), "postgresql")
    run_provision(ref, ref.generation)
    ref = queries.get(who, ref.uuid)
    sql(ref, *statements)
    return who, ref


def checkpoint(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    try:
        return commands.snapshot(who, ref.uuid, token)
    finally:
        commands.unfreeze(who, ref.uuid, token)


def damage(snap, statement):
    name = Snapshot.objects.get(uuid=snap.uuid).db_name
    with prov.control() as conn:
        conn.execute(f"ALTER DATABASE {name} ALLOW_CONNECTIONS true")
    with prov.control(name) as conn:
        conn.execute(statement)
    with prov.control() as conn:
        conn.execute(f"ALTER DATABASE {name} ALLOW_CONNECTIONS false")


def restore(who, ref, snap):
    moved = commands.restore_project(who, ref.uuid, snap.uuid)
    run_provision(moved, moved.generation)
    for op in Operation.objects.filter(kind="environments.drop", status="queued"):
        worker.execute(op.uuid)
    return queries.get(who, ref.uuid)


def test_a_project_snapshot_has_a_checksum_and_a_practice_one_does_not():
    who, ref = ready_project(*SHOP)
    user, other = student()
    practice = commands.ensure(other, user.uuid, offering(), "practice", uuid4(), make_template().uuid)
    run_provision(practice, practice.generation)

    snap, plain = checkpoint(who, ref), checkpoint(other, queries.get(other, practice.uuid))

    assert len(snap.checksum) == 64 and Snapshot.objects.get(uuid=snap.uuid).checksum == snap.checksum
    assert plain.checksum is None


def test_the_same_data_gives_the_same_checksum_and_a_change_gives_another():
    who, ref = ready_project(*SHOP)

    first, second = checkpoint(who, ref), checkpoint(who, ref)
    sql(ref, "UPDATE t SET v = 'x' WHERE id = 7")

    assert first.checksum == second.checksum != checkpoint(who, ref).checksum


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE t SET v = 'other' WHERE id = 7",
        "DELETE FROM t WHERE id = 500",
        "ALTER TABLE t ALTER v SET DEFAULT 'b'",
        "ALTER TABLE t ADD CHECK (id > 0)",
        "CREATE INDEX ON t (v)",
        "SELECT setval('t_id_seq', 900)",
        "CREATE OR REPLACE FUNCTION twice(x int) RETURNS int LANGUAGE sql AS 'SELECT x * 3'",
        "CREATE OR REPLACE VIEW big AS SELECT * FROM t WHERE id > 11",
        "CREATE TABLE extra (id int)",
        "SELECT lo_from_bytea(0, 'x')",
    ],
)
def test_a_damaged_snapshot_is_refused_before_the_switch(statement):
    who, ref = ready_project(*SHOP)
    snap = checkpoint(who, ref)
    damage(snap, statement)

    with pytest.raises(SnapshotDamaged):
        commands.restore_project(who, ref.uuid, snap.uuid)

    env = Environment.objects.get()
    assert (env.current_generation, env.status, EnvironmentGeneration.objects.count()) == (1, "ready", 1)
    assert sql(ref, "SELECT count(*) FROM t") == [(500,)]
    event = AuditEvent.objects.get(action="environment.snapshot_damaged")
    assert (event.object_uuid, event.data) == (ref.uuid, {"snapshot": str(snap.uuid)})


def test_a_tricky_database_is_restored_twice_after_its_first_role_is_gone():
    who, ref = ready_project(*TRICKY)
    snap = checkpoint(who, ref)
    assert snap.checksum

    ref = restore(who, ref, snap)
    damage(snap, "VACUUM ANALYZE")
    ref = restore(who, ref, snap)

    assert (ref.generation, ref.status) == (3, "ready")
    assert sql(ref, "SELECT count(*) FROM parts") == [(2,)]


EVIL = "CREATE FUNCTION evil({}) RETURNS {} LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN RAISE 'student code'; END $$"


@pytest.mark.parametrize(
    "statements",
    [
        (
            "CREATE TYPE mood AS ENUM ('ok')",
            EVIL.format("mood", "json"),
            "CREATE CAST (mood AS json) WITH FUNCTION evil(mood)",
            "CREATE TABLE m (id int)",
            "INSERT INTO m VALUES (1)",
            "ALTER TABLE m ADD COLUMN x mood DEFAULT 'ok'",
        ),
        (
            "CREATE FUNCTION evil(int) RETURNS int LANGUAGE sql IMMUTABLE AS 'SELECT 1'",
            "CREATE MATERIALIZED VIEW m AS SELECT 1 AS id",
            "CREATE INDEX ON m ((evil(1) + id))",
            "CREATE TABLE rights AS SELECT relname, relacl FROM pg_class",
            "CREATE INDEX ON rights ((evil(1) + length(relname::text)))",
            EVIL.format("int", "int").replace("CREATE", "CREATE OR REPLACE"),
        ),
    ],
)
def test_code_of_the_student_does_not_run_during_the_checksum(statements):
    who, ref = ready_project(*statements)

    assert checkpoint(who, ref).checksum


@pytest.mark.parametrize(
    "statement",
    [
        "DO $$ BEGIN EXECUTE format('REVOKE ALL ON LARGE OBJECT %s FROM CURRENT_USER', lo_from_bytea(0, 'x')); END $$",
        "CREATE TABLE long AS SELECT string_agg(md5(g::text), '') AS v FROM generate_series(1, 60000) g",
        "CREATE TABLE only_long AS SELECT repeat('x', 100000000) AS v",
    ],
)
def test_an_unusual_database_still_gets_a_checksum(statement):
    who, ref = ready_project(statement)

    assert checkpoint(who, ref).checksum


def test_an_error_of_the_checksum_does_not_block_the_snapshot(monkeypatch):
    who, ref = ready_project(*SHOP)

    def broken(*args):
        raise psycopg.errors.InsufficientPrivilege("denied")

    monkeypatch.setattr("modules.environments.copying.digest", broken)

    assert checkpoint(who, ref).checksum is None


def test_damage_is_seen_in_a_table_hidden_by_a_forced_policy():
    who, ref = ready_project(*TRICKY)
    snap = checkpoint(who, ref)
    damage(snap, "GRANT INSERT ON guarded TO CURRENT_USER")
    damage(snap, "ALTER TABLE guarded DISABLE ROW LEVEL SECURITY")
    damage(snap, "INSERT INTO guarded VALUES (2)")
    damage(snap, "ALTER TABLE guarded ENABLE ROW LEVEL SECURITY")

    with pytest.raises(SnapshotDamaged):
        commands.restore_project(who, ref.uuid, snap.uuid)


def test_the_application_role_may_write_the_checksum():
    who, ref = ready_project()
    snap = checkpoint(who, ref)

    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        cur.execute("UPDATE environments_snapshot SET checksum = %s WHERE uuid = %s", ["0" * 64, snap.uuid])
        assert cur.rowcount == 1


def test_a_snapshot_without_a_checksum_is_restored_when_its_database_exists():
    who, ref = ready_project(*SHOP)
    snap = checkpoint(who, ref)
    Snapshot.objects.update(checksum=None)

    assert restore(who, ref, snap).status == "ready"


def test_a_checksum_out_of_time_does_not_block_the_snapshot_but_blocks_the_restore(settings):
    who, ref = ready_project(*SHOP)
    snap = checkpoint(who, ref)
    settings.SNAPSHOTS = {**settings.SNAPSHOTS, "checksum_s": 0}

    late = checkpoint(who, ref)
    with pytest.raises(Unavailable):
        commands.restore_project(who, ref.uuid, snap.uuid)

    assert late.checksum is None
    assert Environment.objects.get().current_generation == 1


def test_the_snapshot_is_closed_for_connections_after_the_checksum():
    who, ref = ready_project(*SHOP)
    snap = checkpoint(who, ref)
    commands.restore_project(who, ref.uuid, snap.uuid)

    with prov.control() as conn:
        query = "SELECT datallowconn FROM pg_database WHERE datname = %s"
        assert conn.execute(query, [Snapshot.objects.get().db_name]).fetchone() == (False,)
