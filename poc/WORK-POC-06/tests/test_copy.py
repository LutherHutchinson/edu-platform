"""Редакция 2: снимок копией базы и замечания повторного ревью."""

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

import cluster
import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import (
    Background,
    Work,
    actual_name,
    assert_clean_failure,
    db_exists,
    fingerprint,
    leftovers,
    log_count,
    make_log,
    owners,
    privileges,
    role_row,
    run_sql,
    spy,
    student,
    wait_active,
)

ROOT = Path(__file__).parent.parent


def public_can_connect(db):
    query = (
        "SELECT has_database_privilege('public', %s, 'CONNECT') OR has_database_privilege('public', %s, 'TEMPORARY')"
    )
    with cluster.admin() as conn:
        return conn.execute(query, [db, db]).fetchone()[0]


def assert_gone(env):
    assert not db_exists(env.db)
    assert not db_exists(env.db + snapshot.FROZEN_SUFFIX)
    assert role_row(env.role) is None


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
UNQUALIFIED_CHECK = [
    "SET search_path = agro",
    "CREATE TABLE allowed (n int)",
    "INSERT INTO allowed VALUES (1)",
    "CREATE FUNCTION agro.ok(v int) RETURNS boolean LANGUAGE plpgsql AS"
    " 'BEGIN RETURN EXISTS (SELECT 1 FROM allowed WHERE n = v); END'",
    "CREATE TABLE checked (n int CHECK (agro.ok(n)))",
    "INSERT INTO checked VALUES (1)",
]
EXPIRING = [
    "CREATE TABLE agro.expiring (until timestamptz CHECK (until > now()))",
    "INSERT INTO agro.expiring VALUES (now() + interval '1 second')",
    "SELECT pg_sleep(1.5)",
]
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


@pytest.mark.parametrize("kind", TRAPS)
def test_n16_student_code_does_not_run_on_snapshot_or_restore(send, copy_of, reset, work, kind):
    volatility, statements = TRAPS[kind]
    run_sql(work.env, TRAP.format(volatility=volatility, source=work.env.db), *statements)
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    copy = copy_of(work)
    assert fingerprint(copy.db) == before
    assert privileges(copy) == (False, False, False, False, 0)
    # ловушка взведена: в копии под другим именем обращение к ней падает
    fire = "REFRESH MATERIALIZED VIEW agro.m" if kind == "matview" else "INSERT INTO agro.t VALUES (2)"
    with pytest.raises(psycopg.errors.RaiseException, match="student code ran"):
        run_sql(copy, fire)
    assert fingerprint(reset(work, 1).db) == before


def test_b18_unqualified_check_function_is_restorable(send, copy_of, work):
    run_sql(work.env, *UNQUALIFIED_CHECK)
    assert send(work) == "succeeded"
    assert run_sql(copy_of(work), "SELECT n FROM agro.checked") == [(1,)]


def test_b18_expired_check_survives_archive(archive, reopen, work):
    run_sql(work.env, *EXPIRING)
    snap = archive(work)
    assert_gone(work.env)
    assert run_sql(reopen(work, snap), "SELECT count(*) FROM agro.expiring") == [(1,)]


def test_p01_stale_matview_is_kept(send, copy_of, work):
    run_sql(
        work.env,
        "CREATE TABLE agro.src (n int)",
        "CREATE MATERIALIZED VIEW agro.stale AS SELECT count(*) AS n FROM agro.src",
        "INSERT INTO agro.src VALUES (1)",
    )
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    copy = copy_of(work)
    assert fingerprint(copy.db) == before
    assert owners(copy.db) == {copy.role}
    assert role_row(copy.role) == role_row(work.env.role)
    assert not public_can_connect(copy.db)


def test_p01_public_grants_are_kept(send, copy_of, work):
    run_sql(work.env, "GRANT SELECT ON agro.field TO PUBLIC")
    assert send(work) == "succeeded"
    query = "SELECT has_table_privilege('public', 'agro.field', 'SELECT')"
    with cluster.admin(copy_of(work).db) as conn:
        assert conn.execute(query).fetchone() == (True,)


@pytest.mark.parametrize("kind", HOSTILE)
def test_n17_student_cannot_prevent_snapshot(send, copy_of, work, kind):
    run_sql(work.env, *HOSTILE[kind])
    before = fingerprint(work.env.db)
    assert send(work) == "succeeded"
    copy = copy_of(work)
    assert fingerprint(copy.db) == before
    # права на собственную базу после снимка не потеряны
    run_sql(work.env, "CREATE TEMP TABLE t (n int)")
    if kind == "revoked_select":
        for env in (work.env, copy):
            with cluster.admin(actual_name(env.db)) as conn:
                query = "SELECT has_table_privilege(%s, 'agro.reading', 'SELECT')"
                assert conn.execute(query, [env.role]).fetchone() == (False,)


def assert_snapshot_protected(pg, env, snap):
    with cluster.admin() as conn:
        query = "SELECT datallowconn FROM pg_database WHERE datname = %s"
        assert conn.execute(query, [snap]).fetchone() == (False,)
        # после архивации роли студента уже нет, тогда и строк нет
        query = "SELECT 1 FROM pg_roles WHERE rolname = %s AND pg_has_role(oid, %s, 'MEMBER')"
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [env.role]).fetchone():
            assert conn.execute(query, [env.role, snap]).fetchone() is None
    assert not public_can_connect(snap)
    assert role_row(snap)[0] is False
    with pytest.raises(Exception, match="referenced"):
        snapshot.discard(pg, snap)
    for query in ("DELETE FROM db_copy WHERE name = %s", "UPDATE db_copy SET ready = false WHERE name = %s"):
        with pytest.raises(
            (psycopg.errors.InsufficientPrivilege, psycopg.errors.IntegrityError, psycopg.errors.RaiseException)
        ):
            ledger.rows(query, snap)
    assert db_exists(snap)


def test_n15_submission_snapshot_is_closed_and_kept(pg, send, work):
    assert send(work) == "succeeded"
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert_snapshot_protected(pg, work.env, snap)
    with student(work.env) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(f"DROP DATABASE {snap}")


def test_n15_archive_snapshot_survives_cleanup(pg, archive, reopen, work):
    before = fingerprint(work.env.db)
    snap = archive(work)
    assert_snapshot_protected(pg, work.env, snap)
    submit.cleanup(pg)
    assert fingerprint(reopen(work, snap).db) == before


def test_c15_commit_rejects_unknown_and_foreign_snapshot(pg, work):
    other = pg.create_env()
    ledger.register(other)
    foreign = submit.take(pg, other.db)
    op = submit.accept(pg, work.attempt, "k1")
    snapshot.freeze(pg, work.env.db, op)
    try:
        for snap in ("snap_0000000000000000", foreign):
            with pytest.raises(submit.Conflict):
                submit.commit(op, snap)
    finally:
        snapshot.unfreeze(pg, work.env.db, op)
    assert ledger.submissions(work.attempt) == []


def test_c19_parallel_snapshots_and_restores(pg, send, copy_of):
    works = []
    for i in range(4):
        env = pg.create_env()
        ledger.register(env)
        run_sql(env, "CREATE TABLE agro.mark (n int)", f"INSERT INTO agro.mark VALUES ({i})")
        works.append(Work(env, ledger.new_attempt(env.db)))
    runs = [Background(lambda w=w: send(w)) for w in works]
    assert [(r.wait(120).error, r.result) for r in runs] == [(None, "succeeded")] * 4
    # восстановления одного снимка идут одновременно со снимком другой среды
    extra = Work(works[1].env, ledger.new_attempt(works[1].name))
    parallel = Background(lambda: send(extra))
    copies = [Background(lambda: copy_of(works[0])) for _ in range(4)]
    assert [c.wait(120).error for c in copies] == [None] * 4
    assert (parallel.wait(120).error, parallel.result) == (None, "succeeded")
    assert len({c.result.db for c in copies}) == 4
    run_sql(copies[0].result, "UPDATE agro.mark SET n = 100")
    for c in [*copies[1:], Background(lambda: copy_of(works[0])).wait(60)]:
        assert run_sql(c.result, "SELECT n FROM agro.mark") == [(0,)]
    for i, w in enumerate(works):
        assert run_sql(copy_of(w), "SELECT n FROM agro.mark") == [(i,)]
        run_sql(w.env, "SELECT 1")


LIMITS = [("COPY_TIMEOUT", 0.001, "timeout"), ("MAX_SIZE", 1024, "too large")]


def assert_no_copy_running():
    query = "SELECT 1 FROM pg_stat_activity WHERE state = 'active' AND query LIKE 'CREATE DATABASE%'"
    with cluster.admin() as conn:
        assert conn.execute(query).fetchone() is None


@pytest.mark.parametrize("limit, value, reason", LIMITS)
def test_b13_copy_over_limit_publishes_nothing(pg, send, work, monkeypatch, caplog, limit, value, reason):
    submit.cleanup(pg)
    monkeypatch.setattr(snapshot, limit, value)
    before = leftovers()
    assert send(work) == "failed"
    assert reason in caplog.text
    assert_no_copy_running()
    assert leftovers() == before
    assert_clean_failure(work)


def test_b13_restore_over_time_limit_leaves_nothing(pg, send, copy_of, work, monkeypatch):
    assert send(work) == "succeeded"
    submit.cleanup(pg)
    before = leftovers()
    monkeypatch.setattr(snapshot, "COPY_TIMEOUT", 0.001)
    with pytest.raises(snapshot.RestoreFailed):
        copy_of(work)
    assert_no_copy_running()
    assert leftovers() == before


def test_b13_missing_snapshot_is_not_restored(pg):
    before = leftovers()
    with pytest.raises(snapshot.RestoreFailed):
        snapshot.restore(pg, "snap_0000000000000000")
    assert leftovers() == before


def kill_worker(pg, point, *args):
    env = os.environ | {
        "POC_CRASH": point,
        "POC_PROVISIONER_PASSWORD": pg._password,
        "POC_APP_PASSWORD": ledger._PASSWORD,
    }
    done = subprocess.run([sys.executable, "worker.py", *map(str, args)], cwd=ROOT, env=env, timeout=90)
    assert done.returncode == -signal.SIGKILL


def unready():
    return {row[0] for row in ledger.rows("SELECT name FROM db_copy WHERE NOT ready")}


@pytest.mark.parametrize("point", ["after_clone", "mid_reassign", "before_ready"])
def test_b12_b21_kill_during_copy(pg, deliver, copy_of, work, point):
    submit.cleanup(pg)
    state = fingerprint(work.env.db)
    before = leftovers()
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, point, "run", op)
    # убийство застало копию: база уже есть, учтена и не готова
    [partial] = [name for kind, name in leftovers() - before if kind == "db" and name.startswith("snap_")]
    assert partial in unready()
    with pytest.raises(submit.Conflict):
        submit.commit(op, partial)
    assert deliver(op) == "succeeded"
    submit.cleanup(pg)
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert snap != partial
    assert leftovers() - before == {("db", snap), ("role", snap)}
    run_sql(work.env, "CREATE TEMP TABLE t (n int)")
    copy = copy_of(work)
    assert fingerprint(copy.db) == state
    assert owners(copy.db) == {copy.role}


def test_b21_kill_during_restore_leaves_nothing_after_cleanup(pg, send, work):
    assert send(work) == "succeeded"
    submit.cleanup(pg)
    before = leftovers()
    kill_worker(pg, "mid_reassign", "restore", work.attempt)
    assert leftovers() != before
    submit.cleanup(pg)
    assert leftovers() == before


@pytest.mark.parametrize("point", ["after_freeze", "after_copy"])
def test_b21_recover_releases_killed_archive(pg, work, point):
    submit.cleanup(pg)
    before = leftovers()
    kill_worker(pg, point, "archive", work.name)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    submit.recover(pg)
    submit.cleanup(pg)
    run_sql(work.env, "CREATE TEMP TABLE t (n int)")
    assert leftovers() == before


def test_b21_kill_after_archive_drop_keeps_snapshot(pg, reopen, work):
    state = fingerprint(work.env.db)
    kill_worker(pg, "after_drop", "archive", work.name)
    assert_gone(work.env)
    submit.recover(pg)
    submit.cleanup(pg)
    [(snap,)] = ledger.rows("SELECT archive FROM environment WHERE name = %s", work.name)
    assert fingerprint(reopen(work, snap).db) == state


@pytest.mark.parametrize("renamed_back", [False, True])
def test_b21_recover_repeats_lost_unfreeze(pg, send, work, monkeypatch, renamed_back):
    original = snapshot.unfreeze
    calls = []

    def lost(*args):
        calls.append(args)
        raise psycopg.OperationalError("control channel is down")

    monkeypatch.setattr(snapshot, "unfreeze", lost)
    assert send(work) == "succeeded"
    monkeypatch.setattr(snapshot, "unfreeze", original)
    assert calls
    if renamed_back:
        # unfreeze оборвался посередине: имя вернулось, а вход ещё закрыт
        with cluster.admin() as conn:
            conn.execute(f"ALTER DATABASE {work.env.db}{snapshot.FROZEN_SUFFIX} RENAME TO {work.env.db}")
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    submit.recover(pg)
    run_sql(work.env, "CREATE TEMP TABLE t (n int)")


def test_b21_recover_keeps_running_operation_frozen(pg, deliver, work):
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, "after_freeze", "run", op)
    submit.recover(pg)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    assert deliver(op) == "succeeded"


def maintain_inside(pg, monkeypatch, name, check):
    """Запускает recover и cleanup посреди живой операции."""
    seen = []

    def maintain(*args):
        submit.recover(pg)
        submit.cleanup(pg)
        check()
        seen.append(True)

    spy(monkeypatch, name, after=maintain)
    return seen


def assert_closed(env):
    with pytest.raises(psycopg.OperationalError):
        student(env).close()


def test_b21_maintenance_does_not_disturb_send(pg, send, copy_of, work, monkeypatch):
    seen = maintain_inside(pg, monkeypatch, "take", lambda: assert_closed(work.env))
    assert send(work) == "succeeded"
    assert seen
    copy = copy_of(work)
    submit.cleanup(pg)
    run_sql(copy, "SELECT 1")


def test_b21_maintenance_does_not_disturb_archive(pg, archive, reopen, work, monkeypatch):
    seen = maintain_inside(pg, monkeypatch, "take", lambda: assert_closed(work.env))
    snap = archive(work)
    assert seen
    run_sql(reopen(work, snap), "SELECT 1")


def test_b21_maintenance_does_not_disturb_reset(pg, send, reset, work, monkeypatch):
    assert send(work) == "succeeded"

    def claimed():
        with pytest.raises(submit.Conflict, match="frozen"):
            reset(work, 1)

    seen = maintain_inside(pg, monkeypatch, "restore", claimed)
    new = reset(work, 1)
    assert seen
    run_sql(new, "SELECT 1")


def assert_new_attempt_accepted(pg, work):
    submit.accept(pg, work.attempt, "k2")


@pytest.mark.parametrize("broken_step", ["take", "commit"])
def test_b20_persistent_error_ends_in_clean_failure(pg, deliver, work, monkeypatch, broken_step):
    submit.cleanup(pg)
    before = leftovers()
    calls = []

    def broken(*args, **kw):
        calls.append(args)
        raise OSError("storage is read only")

    monkeypatch.setattr(submit, broken_step, broken)
    op = submit.accept(pg, work.attempt, "k1")
    for _ in range(2):
        with pytest.raises(OSError):
            deliver(op)
    assert deliver(op) == "failed"
    assert len(calls) == 3
    assert_clean_failure(work)
    submit.cleanup(pg)
    assert leftovers() == before
    assert_new_attempt_accepted(pg, work)


def test_b20_repeated_kill_ends_in_clean_failure(pg, deliver, work, monkeypatch):
    op = submit.accept(pg, work.attempt, "k1")
    for _ in range(3):
        kill_worker(pg, "after_freeze", "run", op)
    calls = spy(monkeypatch, "take")
    assert deliver(op) == "failed"
    assert calls == []
    assert_clean_failure(work)
    assert_new_attempt_accepted(pg, work)


def test_b22_partial_drop_on_reset_keeps_working_environment(reset, work):
    # грант на чужом объекте не даёт удалить роль после того, как база уже удалена
    with cluster.admin() as conn:
        conn.execute(f"GRANT TEMPORARY ON DATABASE postgres TO {work.env.role}")
    try:
        with contextlib.suppress(psycopg.Error):
            reset(work, 1)
        assert not db_exists(work.env.db)
        assert role_row(work.env.role) is not None
        db, generation = ledger.environment(work.name)
        assert generation == 2
        assert role_row(db)[0] is True
        with cluster.admin(db) as conn:
            assert conn.execute("SELECT has_database_privilege(%s, %s, 'CONNECT')", [db, db]).fetchone() == (True,)
            assert conn.execute("SELECT count(*) FROM agro.reading").fetchone() == (10000,)
        assert ledger.rows("SELECT frozen_by FROM environment WHERE name = %s", work.name) == [(None,)]
    finally:
        with cluster.admin() as conn:
            if role_row(work.env.role):
                conn.execute(f"REVOKE TEMPORARY ON DATABASE postgres FROM {work.env.role}")


def test_n07_idle_transaction_blocks_accept(pg, work):
    with student(work.env, autocommit=False) as conn:
        conn.execute("SELECT 1")
        with pytest.raises(submit.Conflict, match="session_open"):
            submit.accept(pg, work.attempt, "k1")
        conn.rollback()


def begin_separately(conn):
    conn.execute("BEGIN")
    conn.execute("INSERT INTO agro.log SELECT 1 FROM pg_sleep(3) /* n07 */")


def begin_in_one_message(conn):
    conn.execute("BEGIN; INSERT INTO agro.log SELECT 1 FROM pg_sleep(3) /* n07 */")


def assert_transaction_kept(pg, work, conn, caplog):
    assert "session_open" in caplog.text
    assert_clean_failure(work)
    conn.execute("COMMIT")
    assert run_sql(work.env, "SELECT n FROM agro.log") == [(1,)]
    submit.accept(pg, work.attempt, "k2")


@pytest.mark.parametrize("begin", [begin_separately, begin_in_one_message])
def test_n07_running_transaction_fails_after_drain(pg, deliver, work, caplog, begin):
    make_log(work.env)
    with student(work.env) as conn:
        running = Background(lambda: begin(conn))
        wait_active(work.env.db, "n07")
        op = submit.accept(pg, work.attempt, "k1")
        assert running.is_alive()
        assert deliver(op) == "failed"
        assert running.wait().error is None
        assert_transaction_kept(pg, work, conn, caplog)


def test_n07_transaction_opened_after_accept_is_not_rolled_back(pg, deliver, work, caplog):
    make_log(work.env)
    op = submit.accept(pg, work.attempt, "k1")
    with student(work.env) as conn:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO agro.log VALUES (1)")
        assert deliver(op) == "failed"
        assert_transaction_kept(pg, work, conn, caplog)


def test_n07_transaction_longer_than_drain_is_rolled_back(pg, send, copy_of, work, monkeypatch):
    make_log(work.env)
    monkeypatch.setattr(snapshot, "DRAIN_TIMEOUT", 0.5)
    with student(work.env) as conn:
        running = Background(lambda: begin_separately(conn))
        wait_active(work.env.db, "n07")
        assert send(work) == "succeeded"
        assert running.wait().error is not None
    assert log_count(copy_of(work).db) == 0


def test_n07_open_transaction_does_not_block_archive(pg, archive, reopen, work):
    make_log(work.env)
    # без with: выход из блока попытался бы закрыть транзакцию на уже разорванном соединении
    conn = student(work.env)
    try:
        conn.execute("BEGIN")
        conn.execute("INSERT INTO agro.log VALUES (1)")
        snap = archive(work)
    finally:
        conn.close()
    assert log_count(reopen(work, snap).db) == 0


@pytest.mark.parametrize("params", [None, [2]])
def test_n07_single_statement_does_not_block_accept(pg, work, params):
    query = "SELECT pg_sleep(%s) /* n07s */" if params else "SELECT pg_sleep(2) /* n07s */"

    def statement():
        with student(work.env) as conn:
            conn.execute(query, params)

    running = Background(statement)
    wait_active(work.env.db, "n07s")
    submit.accept(pg, work.attempt, "k1")
    assert running.wait().error is None
