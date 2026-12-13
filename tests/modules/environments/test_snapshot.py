from uuid import uuid4

import psycopg
import pytest
from check_support import ensure_copied
from cluster_support import (  # noqa: F401
    clean_cluster,
    connect_as,
    db_names,
    db_of,
    home,
    make_ready,
    make_teacher,
    prov,
    run_provision,
)
from django.conf import settings
from django.db import ProgrammingError, connection, transaction
from people import actor, guest

from modules.audit.models import AuditEvent
from modules.environments import commands, queries
from modules.environments.contracts import SnapshotRef
from modules.environments.copying import SnapshotMissing
from modules.environments.exceptions import Conflict, NotFound, Unavailable, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import check_provisioner
from modules.operations import worker

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

DATA = [
    "CREATE SCHEMA agro",
    "CREATE TABLE agro.reading (id serial PRIMARY KEY, val int)",
    "INSERT INTO agro.reading (val) VALUES (10), (20)",
    "CREATE MATERIALIZED VIEW agro.stale AS SELECT count(*) AS n FROM agro.reading",
    "INSERT INTO agro.reading (val) VALUES (30)",
    "GRANT SELECT ON agro.reading TO PUBLIC",
]


def student_sql(db, *statements, autocommit=True):
    with connect_as(db, autocommit=autocommit) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else None
        return out


def freeze(who, ref):
    token = uuid4()
    commands.freeze(who, ref.uuid, ref.generation, token)
    return token


def take(who, ref):
    token = freeze(who, ref)
    try:
        return commands.snapshot(who, ref.uuid, token)
    finally:
        commands.unfreeze(who, ref.uuid, token)


def snap_name(snap):
    return Snapshot.objects.get(uuid=snap.uuid).db_name


def restored(snap, who=None):
    """Проверочная копия снимка с готовой базой."""
    user = who or make_teacher()
    ref = commands.create_check_copy(user, snap.uuid, uuid4())
    run_provision(ref, ref.generation)
    return ref


def catalog(db):
    """Владелец, RLS и права объектов схемы agro; имя роли заменено, чтобы сравнивать базы между собой."""
    query = (
        "SELECT relname, pg_get_userbyid(relowner) = current_database(), relrowsecurity, relforcerowsecurity,"
        " replace(coalesce(relacl::text, ''), current_database(), 'R'),"
        " has_schema_privilege(current_database(), 'agro', 'USAGE'),"
        " has_table_privilege(current_database(), c.oid, 'SELECT')"
        " FROM pg_class c WHERE relnamespace = 'agro'::regnamespace AND relkind = 'r' ORDER BY relname"
    )
    with home(db).control(db) as conn:
        return conn.execute(query).fetchall()


def admin_scalar(db, query, *args):
    with home(db).control(db) as conn:
        return conn.execute(query, args).fetchone()[0]


# F-SNP-01
def test_snapshot_is_published_whole_and_closed_to_everyone_but_the_cluster_control():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)
    token = freeze(who, ref)

    snap = commands.snapshot(who, ref.uuid, token)

    assert isinstance(snap, SnapshotRef)
    assert (snap.generation, snap.size > 0) == (1, True)
    row = Snapshot.objects.get(uuid=snap.uuid)
    assert (row.status, row.generation, row.size) == ("ready", 1, snap.size)
    assert row.db_name.startswith("snap_") and row.db_name in db_names()
    assert admin_scalar("postgres", "SELECT datallowconn FROM pg_database WHERE datname = %s", row.db_name) is False
    assert (
        admin_scalar(
            "postgres",
            "SELECT has_database_privilege('public', %s, 'CONNECT')"
            " OR has_database_privilege('public', %s, 'TEMPORARY')",
            row.db_name,
            row.db_name,
        )
        is False
    )
    assert admin_scalar("postgres", "SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", row.db_name) is False
    with pytest.raises(psycopg.OperationalError):
        connect_as(db_of(ref), db=row.db_name)
    commands.unfreeze(who, ref.uuid, token)


def test_snapshot_ref_hides_the_database_name_and_is_read_by_the_owner():
    _, who, ref = make_ready()
    snap = take(who, ref)

    assert queries.snapshot_ref(who, snap.uuid) == snap
    assert snap_name(snap) not in repr(snap)
    with pytest.raises(NotFound):
        queries.snapshot_ref(actor(user=uuid4()), snap.uuid)
    with pytest.raises(NotFound):
        queries.snapshot_ref(guest(), snap.uuid)
    with pytest.raises(NotFound):
        queries.snapshot_ref(who, uuid4())


def test_snapshot_needs_the_callers_own_freeze():
    _, who, ref = make_ready()

    with pytest.raises(Conflict):
        commands.snapshot(who, ref.uuid, uuid4())
    token = freeze(who, ref)
    with pytest.raises(Conflict):
        commands.snapshot(who, ref.uuid, uuid4())
    commands.unfreeze(who, ref.uuid, token)
    with pytest.raises(Conflict):
        commands.snapshot(who, ref.uuid, token)

    assert not Snapshot.objects.exists()
    assert not [n for n in db_names() if n.startswith("snap_")]


@pytest.mark.parametrize("token", [None, "x", 1, b"x" * 16])
def test_snapshot_token_is_validated(token):
    _, who, ref = make_ready()

    with pytest.raises(ValidationError):
        commands.snapshot(who, ref.uuid, token)


def test_snapshot_is_for_the_owner_only():
    _, who, ref = make_ready()
    token = freeze(who, ref)

    for stranger in (actor(user=uuid4()), guest()):
        with pytest.raises(NotFound):
            commands.snapshot(stranger, ref.uuid, token)

    commands.unfreeze(who, ref.uuid, token)


def test_snapshot_is_audited_without_names_or_data():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)

    snap = take(who, ref)

    events = AuditEvent.objects.filter(action="environment.snapshot_created")
    assert events.count() == 1
    text = repr(list(events.values()))
    assert snap_name(snap) not in text and db_of(ref) not in text and "agro" not in text


# F-SNP-01, P01
def test_restored_copy_matches_the_source_with_schema_rows_sequences_matview_and_grants():
    _, who, ref = make_ready()
    db = db_of(ref)
    student_sql(db, *DATA)
    probe = (
        "SELECT (SELECT array_agg(val ORDER BY id) FROM agro.reading), (SELECT n FROM agro.stale),"
        " (SELECT last_value FROM agro.reading_id_seq),"
        " has_table_privilege('public', 'agro.reading', 'SELECT')"
    )
    before = student_sql(db, probe)
    snap = take(who, ref)

    copy = restored(snap)

    new = db_of(copy)
    assert new != db
    assert student_sql(new, probe) == before == [([10, 20, 30], 2, 3, True)]
    owners = admin_scalar(
        new,
        "SELECT array_agg(DISTINCT pg_get_userbyid(relowner)) FROM pg_class WHERE relnamespace = 'agro'::regnamespace",
    )
    assert owners == [new]
    student_sql(new, "INSERT INTO agro.reading (val) VALUES (40)")
    assert student_sql(new, "SELECT last_value FROM agro.reading_id_seq") == [(4,)]


def test_restored_copy_keeps_large_objects():
    _, who, ref = make_ready()
    with connect_as(db_of(ref)) as conn:
        oid = conn.execute("SELECT lo_from_bytea(0, 'blob-data'::bytea)").fetchone()[0]
    snap = take(who, ref)

    copy = restored(snap)

    with connect_as(db_of(copy)) as conn:
        assert bytes(conn.execute("SELECT lo_get(%s)", [oid]).fetchone()[0]) == b"blob-data"


# F-SNP-02, P02
def test_snapshot_stays_as_it_was_when_the_student_keeps_working():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)
    snap = take(who, ref)

    student_sql(db_of(ref), "DELETE FROM agro.reading", "DROP SCHEMA agro CASCADE")
    copy = restored(snap)

    assert student_sql(db_of(copy), "SELECT count(*) FROM agro.reading") == [(3,)]


# F-SNP-02, N15
def test_student_cannot_open_change_or_drop_the_snapshot():
    _, who, ref = make_ready()
    snap = take(who, ref)
    name = snap_name(snap)
    db = db_of(ref)

    for target in (name, "postgres"):
        with pytest.raises(psycopg.OperationalError):
            connect_as(db, db=target)
    with connect_as(db, autocommit=True) as conn:
        for text in (f"DROP DATABASE {name}", f"DROP ROLE {name}", f"ALTER DATABASE {name} ALLOW_CONNECTIONS true"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(text)
    assert name in db_names()


def test_student_role_is_not_a_member_of_the_snapshot_holder():
    _, who, ref = make_ready()
    snap = take(who, ref)

    query = "SELECT pg_has_role(%s, %s, 'MEMBER')"
    assert admin_scalar("postgres", query, db_of(ref), snap_name(snap)) is False


def test_app_role_cannot_delete_or_rewrite_snapshot_rows():
    _, who, ref = make_ready()
    snap = take(who, ref)
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    for sql_text in (
        "DELETE FROM environments_snapshot",
        "UPDATE environments_snapshot SET db_name = 'x'",
        "UPDATE environments_snapshot SET generation = 9",
        "UPDATE environments_snapshot SET environment_id = environment_id + 1",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(sql_text)
    assert queries.snapshot_ref(who, snap.uuid) == snap


# F-SNP-03, P03
def test_check_copy_is_a_new_environment_of_kind_check_owned_by_the_caller():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)
    snap = take(who, ref)
    checker = make_teacher()
    run = uuid4()

    copy = commands.create_check_copy(checker, snap.uuid, run)

    assert (copy.kind, copy.status, copy.generation) == ("check", "provisioning", 1)
    assert copy.uuid != ref.uuid
    env = Environment.objects.get(uuid=copy.uuid)
    assert (env.workspace.owner_id, env.workspace.scope_uuid) == (checker.user_uuid, run)
    assert env.workspace.offering_uuid == Environment.objects.get(uuid=ref.uuid).workspace.offering_uuid
    gen = EnvironmentGeneration.objects.get(environment=env)
    assert (gen.origin, gen.restored_from.uuid) == ("snapshot", snap.uuid)
    assert gen.db_name != db_of(ref)
    with pytest.raises(NotFound):
        queries.get(who, copy.uuid)


def test_check_copy_is_repeatable_for_the_same_run():
    _, who, ref = make_ready()
    snap = take(who, ref)
    checker, run = make_teacher(), uuid4()

    first = commands.create_check_copy(checker, snap.uuid, run)
    second = commands.create_check_copy(checker, snap.uuid, run)

    assert first.uuid == second.uuid
    assert Environment.objects.filter(workspace__kind="check").count() == 1


def test_check_copy_is_ready_only_after_provisioning_from_the_snapshot():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)
    snap = take(who, ref)
    checker = make_teacher()

    copy = restored(snap, checker)

    state = queries.get(checker, copy.uuid)
    assert state.status == "ready"
    assert check_provisioner.ready(db_of(copy))


@pytest.mark.parametrize("who", [lambda: actor(), lambda: actor("teacher", mfa=False), guest])
def test_only_owner_or_teacher_with_mfa_creates_check_copy(who):
    _, owner, ref = make_ready()
    snap = take(owner, ref)

    with pytest.raises(NotFound):
        commands.create_check_copy(who(), snap.uuid, uuid4())

    assert not Environment.objects.filter(workspace__kind="check").exists()


def test_unknown_snapshot_and_bad_run_are_refused():
    checker = make_teacher()

    with pytest.raises(NotFound):
        commands.create_check_copy(checker, uuid4(), uuid4())
    _, who, ref = make_ready()
    snap = take(who, ref)
    for run in (None, "x", 1):
        with pytest.raises(ValidationError):
            commands.create_check_copy(checker, snap.uuid, run)


def unfinished(ref, status="preparing"):
    """Строка снимка, которая не стала готовой; базу под неё создавать не нужно."""
    return Snapshot.objects.create(
        environment=Environment.objects.get(uuid=ref.uuid),
        generation=1,
        db_name="snap_" + uuid4().hex[:16],
        token=uuid4(),
        status=status,
    )


def test_snapshot_that_is_not_ready_is_not_found():
    _, who, ref = make_ready()
    row = unfinished(ref)

    with pytest.raises(NotFound):
        commands.create_check_copy(make_teacher(), row.uuid, uuid4())
    with pytest.raises(NotFound):
        queries.snapshot_ref(who, row.uuid)


# F-SNP-03, B18
def test_reset_from_snapshot_restores_data_and_origin():
    _, who, ref = make_ready()
    student_sql(db_of(ref), *DATA)
    snap = take(who, ref)
    student_sql(db_of(ref), "DROP SCHEMA agro CASCADE")

    new = commands.reset(who, ref.uuid, 1, snap)

    assert (new.generation, new.status) == (2, "resetting")
    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=2)
    assert (gen.origin, gen.restored_from.uuid) == ("snapshot", snap.uuid)
    run_provision(ref, 2)
    assert queries.get(who, ref.uuid).status == "ready"
    assert student_sql(db_of(ref, 2), "SELECT count(*) FROM agro.reading") == [(3,)]


def test_reset_from_template_is_unchanged_without_a_snapshot():
    _, who, ref = make_ready()

    commands.reset(who, ref.uuid, 1, "template")

    gen = EnvironmentGeneration.objects.get(environment__uuid=ref.uuid, number=2)
    assert (gen.origin, gen.restored_from) == ("template", None)


def test_reset_refuses_foreign_unknown_and_unfinished_snapshots():
    _, who, ref = make_ready()
    _, other, other_ref = make_ready()
    foreign = take(other, other_ref)
    mine = SnapshotRef(unfinished(ref, "failed").uuid, 1, 1, ref.uuid)

    for snap in (foreign, mine, SnapshotRef(uuid4(), 1, 1, ref.uuid)):
        with pytest.raises(NotFound):
            commands.reset(who, ref.uuid, 1, snap)

    assert Environment.objects.get(uuid=ref.uuid).current_generation == 1


@pytest.mark.parametrize("source", ["archive", "x", None, 5])
def test_reset_source_is_validated(source):
    _, who, ref = make_ready()

    with pytest.raises(ValidationError):
        commands.reset(who, ref.uuid, 1, source)


# объекты в public, которую студент не получал во владение: право на неё даёт только владение базой
PUBLIC_OBJECTS = {
    "function": ["CREATE FUNCTION public.one() RETURNS int LANGUAGE sql AS 'SELECT 1'"],
    "procedure": ["CREATE PROCEDURE public.noop() LANGUAGE sql AS 'SELECT 1'"],
    "aggregate": ["CREATE AGGREGATE public.total(int) (sfunc = int4pl, stype = int)"],
    "operator": ["CREATE OPERATOR public.=== (leftarg = int, rightarg = int, function = int4pl)"],
    "collation": ['CREATE COLLATION public.plain FROM "C"'],
}
PUBLIC_STATE = (
    "SELECT replace(coalesce(nspacl::text, ''), current_database(), 'R'), pg_get_userbyid(nspowner)"
    " FROM pg_namespace WHERE nspname = 'public'"
)
PUBLIC_OWNERS = (
    "SELECT count(*) FROM (SELECT proowner AS owner, pronamespace AS ns FROM pg_proc"
    " UNION ALL SELECT oprowner, oprnamespace FROM pg_operator"
    " UNION ALL SELECT collowner, collnamespace FROM pg_collation) o"
    " WHERE ns = 'public'::regnamespace AND pg_get_userbyid(owner) = current_database()"
)


@pytest.mark.parametrize("kind", PUBLIC_OBJECTS)
def test_own_objects_in_public_survive_snapshot_and_restore(kind):
    _, who, ref = make_ready()
    source = db_of(ref)
    student_sql(source, *PUBLIC_OBJECTS[kind])

    snap = take(who, ref)
    target = db_of(restored(snap))

    assert admin_scalar(target, PUBLIC_OWNERS) == admin_scalar(source, PUBLIC_OWNERS) > 0
    assert admin_row(target, PUBLIC_STATE) == admin_row(source, PUBLIC_STATE)


# F-SNP-05, N16
TRAP = (
    "CREATE FUNCTION agro.trap(n int) RETURNS boolean LANGUAGE plpgsql {volatility} AS $$ BEGIN"
    " IF current_database() NOT LIKE '{source}%' THEN RAISE EXCEPTION 'student code ran'; END IF;"
    " RETURN true; END $$"
)
TRAPS = {
    "check": ("VOLATILE", ["CREATE TABLE agro.t (n int CHECK (agro.trap(n)))", "INSERT INTO agro.t VALUES (1)"]),
    "domain": (
        "VOLATILE",
        [
            "CREATE DOMAIN agro.d AS int CHECK (agro.trap(VALUE))",
            "CREATE TABLE agro.t (n agro.d)",
            "INSERT INTO agro.t VALUES (1)",
        ],
    ),
    "index": (
        "IMMUTABLE",
        ["CREATE TABLE agro.t (n int)", "INSERT INTO agro.t VALUES (1)", "CREATE INDEX ON agro.t ((agro.trap(n)))"],
    ),
    "matview": ("VOLATILE", ["CREATE MATERIALIZED VIEW agro.m AS SELECT agro.trap(1) AS ok"]),
}


@pytest.mark.parametrize("kind", TRAPS)
def test_student_code_does_not_run_on_snapshot_or_restore(kind):
    _, who, ref = make_ready()
    db = db_of(ref)
    volatility, statements = TRAPS[kind]
    student_sql(db, "CREATE SCHEMA agro", TRAP.format(volatility=volatility, source=db), *statements)

    snap = take(who, ref)
    copy = restored(snap)

    fire = "REFRESH MATERIALIZED VIEW agro.m" if kind == "matview" else "INSERT INTO agro.t VALUES (2)"
    with pytest.raises(psycopg.errors.RaiseException, match="student code ran"):
        student_sql(db_of(copy), fire)


# F-SNP-05, B18
def test_check_with_unqualified_function_is_restorable():
    _, who, ref = make_ready()
    student_sql(
        db_of(ref),
        "CREATE SCHEMA agro",
        "SET search_path = agro",
        "CREATE TABLE allowed (n int)",
        "INSERT INTO allowed VALUES (1)",
        "CREATE FUNCTION agro.ok(v int) RETURNS boolean LANGUAGE plpgsql AS"
        " 'BEGIN RETURN EXISTS (SELECT 1 FROM allowed WHERE n = v); END'",
        "CREATE TABLE checked (n int CHECK (agro.ok(n)))",
        "INSERT INTO checked VALUES (1)",
    )
    snap = take(who, ref)

    assert student_sql(db_of(restored(snap)), "SELECT n FROM agro.checked") == [(1,)]


# F-SNP-05, N17
HOSTILE = {
    "forced_rls": [
        "ALTER TABLE agro.reading ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE agro.reading FORCE ROW LEVEL SECURITY",
    ],
    "revoked_select": ["REVOKE SELECT ON agro.reading FROM CURRENT_USER"],
    "revoked_schema": ["REVOKE ALL ON SCHEMA agro FROM CURRENT_USER"],
    "default_privileges": [
        "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT ALL ON TABLES TO PUBLIC",
    ],
}


@pytest.mark.parametrize("kind", HOSTILE)
def test_student_cannot_prevent_the_snapshot_by_hostile_settings(kind):
    _, who, ref = make_ready()
    db = db_of(ref)
    student_sql(db, *DATA[:3], *HOSTILE[kind])

    snap = take(who, ref)
    copy = restored(snap)

    assert catalog(db_of(copy)) == catalog(db)
    student_sql(db, "CREATE TEMP TABLE t (n int)")


# F-SNP-06
def refused(who, ref, error):
    token = freeze(who, ref)
    before = {n for n in db_names() if n.startswith("snap_")}
    with pytest.raises(error):
        commands.snapshot(who, ref.uuid, token)
    assert {n for n in db_names() if n.startswith("snap_")} == before
    assert Snapshot.objects.get().status == "failed"
    assert AuditEvent.objects.filter(action="environment.snapshot_failed").count() == 1
    assert not AuditEvent.objects.filter(action="environment.snapshot_created").exists()
    # среда остаётся замороженной своим токеном: размораживает вызывающий
    assert queries.get(who, ref.uuid).frozen is True
    commands.unfreeze(who, ref.uuid, token)
    assert queries.get(who, ref.uuid).frozen is False


def test_database_over_the_size_limit_gives_no_snapshot(monkeypatch):
    _, who, ref = make_ready()
    monkeypatch.setitem(settings.SNAPSHOTS, "max_size", 1024)

    refused(who, ref, ValidationError)


def test_database_over_the_object_limit_gives_no_snapshot(monkeypatch):
    _, who, ref = make_ready()
    monkeypatch.setitem(settings.SNAPSHOTS, "max_objects", 5)
    student_sql(db_of(ref), *[f"CREATE TABLE t{i} (n int)" for i in range(10)])

    refused(who, ref, ValidationError)


def test_unlogged_tables_give_no_snapshot():
    _, who, ref = make_ready()
    student_sql(db_of(ref), "CREATE UNLOGGED TABLE u (n int)")

    refused(who, ref, ValidationError)


def test_copy_over_the_time_limit_gives_no_snapshot_and_no_leftovers(monkeypatch):
    _, who, ref = make_ready()
    monkeypatch.setitem(settings.SNAPSHOTS, "copy_s", 0.001)

    refused(who, ref, Unavailable)

    with prov.control() as conn:
        assert not conn.execute("SELECT 1 FROM pg_roles WHERE rolname ~ '^snap_'").fetchone()


def test_restore_over_the_time_limit_leaves_no_database_and_a_repeatable_operation(monkeypatch):
    _, who, ref = make_ready()
    snap = take(who, ref)
    checker = make_teacher()
    copy = commands.create_check_copy(checker, snap.uuid, uuid4())
    ensure_copied(snap_name(snap))
    before = db_names(check_provisioner)
    monkeypatch.setitem(settings.SNAPSHOTS, "copy_s", 0.001)

    run_provision(copy, 1)

    assert db_names(check_provisioner) == before
    assert queries.get(checker, copy.uuid).status == "provisioning"
    worker.sweep()
    monkeypatch.undo()
    run_provision(copy, 1)
    assert queries.get(checker, copy.uuid).status == "ready"


# F-SNP-06
def test_missing_snapshot_is_not_restored():
    before = db_names()

    with pytest.raises(SnapshotMissing):
        prov.restore("snap_0000000000000000", "env_00000000000000aa")

    assert db_names() == before
    with prov.control() as conn:
        assert not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'env_00000000000000aa'").fetchone()


# P3-1 ревью
def test_reset_refuses_a_snapshot_of_another_environment_of_the_same_owner():
    user, who, ref = make_ready()
    other = commands.ensure(
        who, user.uuid, uuid4(), "sandbox", None, Environment.objects.get(uuid=ref.uuid).template.uuid
    )
    run_provision(other, 1)
    foreign = take(who, queries.get(who, other.uuid))

    with pytest.raises(NotFound):
        commands.reset(who, ref.uuid, 1, foreign)


# P3-2 ревью
def test_check_copy_for_the_same_run_refuses_another_snapshot():
    _, who, ref = make_ready()
    first = take(who, ref)
    second = take(who, ref)
    checker, run = make_teacher(), uuid4()
    commands.create_check_copy(checker, first.uuid, run)

    with pytest.raises(Conflict):
        commands.create_check_copy(checker, second.uuid, run)


# P2-3 ревью
@pytest.mark.parametrize("target", ["failed", "abandoned", "preparing"])
def test_database_refuses_to_move_a_ready_snapshot_out_of_ready(target):
    _, who, ref = make_ready()
    snap = take(who, ref)

    with pytest.raises(Exception, match="snapshot state is final"), transaction.atomic():
        Snapshot.objects.filter(uuid=snap.uuid).update(status=target)

    with pytest.raises(ProgrammingError, match="snapshot state is final"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SET LOCAL ROLE edu_app")
            cur.execute("UPDATE environments_snapshot SET status = %s, size = 1", [target])
    assert queries.snapshot_ref(who, snap.uuid) == snap


# P3-8 ревью
def test_restored_copy_keeps_policies_and_default_privileges():
    _, who, ref = make_ready()
    db = db_of(ref)
    student_sql(
        db,
        "CREATE SCHEMA agro",
        "CREATE TABLE agro.reading (id int, val int)",
        "ALTER TABLE agro.reading ENABLE ROW LEVEL SECURITY",
        "CREATE POLICY own ON agro.reading TO CURRENT_USER USING (val > 0)",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA agro GRANT SELECT ON TABLES TO PUBLIC",
    )
    query = (
        "SELECT (SELECT array_agg(replace(polname || ':' || polroles::regrole[]::text, current_database(), 'R'))"
        " FROM pg_policy), (SELECT array_agg(replace(defaclacl::text, current_database(), 'R')) FROM pg_default_acl)"
    )
    before = admin_row(db, query)
    snap = take(who, ref)

    copy = restored(snap)

    assert admin_row(db_of(copy), query) == before
    assert before[0] and before[1]


def admin_row(db, query):
    with home(db).control(db) as conn:
        return conn.execute(query).fetchone()


# P2-4 ревью
def test_learning_cluster_lock_table_fits_the_object_limit():
    with prov.control() as conn:
        value = int(conn.execute("SHOW max_locks_per_transaction").fetchone()[0])

    assert value >= 256
