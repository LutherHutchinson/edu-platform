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
    assert_clean_failure,
    db_exists,
    fingerprint,
    leftovers,
    run_sql,
    student,
    wait_active,
)

ROOT = Path(__file__).parent.parent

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
def test_n16_student_code_does_not_run_on_snapshot_or_restore(send, copy_of, work, kind):
    volatility, statements = TRAPS[kind]
    run_sql(work.env, TRAP.format(volatility=volatility, source=work.env.db), *statements)
    assert send(work) == "succeeded"
    copy = copy_of(work)
    assert run_sql(copy, "SELECT current_user") == [(copy.role,)]


def test_b18_unqualified_check_function_is_restorable(send, copy_of, work):
    run_sql(work.env, *UNQUALIFIED_CHECK)
    assert send(work) == "succeeded"
    assert run_sql(copy_of(work), "SELECT n FROM agro.checked") == [(1,)]


def test_b18_expired_check_survives_archive(archive, reopen, work):
    run_sql(work.env, *EXPIRING)
    snap = archive(work)
    assert not db_exists(work.env.db)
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
    assert fingerprint(copy_of(work).db) == before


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
    assert fingerprint(copy_of(work).db) == before
    # права на собственную базу после снимка не потеряны
    run_sql(work.env, "SELECT 1")


def test_n15_submission_snapshot_is_closed_and_kept(pg, send, work):
    assert send(work) == "succeeded"
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert db_exists(snap)
    for connect in (lambda: cluster.admin(snap), lambda: cluster.connect(snap, work.env.role, work.env.password)):
        with pytest.raises(psycopg.OperationalError):
            connect().close()
    with pytest.raises(Exception, match="referenced"):
        snapshot.discard(pg, snap)
    with pytest.raises(psycopg.Error):
        ledger.rows("DELETE FROM db_copy WHERE name = %s", snap)
    assert db_exists(snap)


def test_c19_parallel_snapshots_and_restores(pg, send, copy_of):
    works = []
    for _ in range(4):
        env = pg.create_env()
        ledger.register(env)
        works.append(Work(env, ledger.new_attempt(env.db)))
    runs = [Background(lambda w=w: send(w)) for w in works]
    assert [(r.wait(120).error, r.result) for r in runs] == [(None, "succeeded")] * 4
    copies = [Background(lambda: copy_of(works[0])) for _ in range(4)]
    assert [c.wait(120).error for c in copies] == [None] * 4
    assert len({c.result.db for c in copies}) == 4
    for w in works:
        run_sql(w.env, "SELECT 1")


@pytest.mark.parametrize("limit, value", [("COPY_TIMEOUT", 0.001), ("MAX_SIZE", 1024)])
def test_b13_copy_over_limit_publishes_nothing(send, work, monkeypatch, limit, value):
    monkeypatch.setattr(snapshot, limit, value, raising=False)
    before = leftovers()
    assert send(work) == "failed"
    assert leftovers() == before
    assert_clean_failure(work)


def kill_worker(pg, point, *args):
    env = os.environ | {
        "POC_CRASH": point,
        "POC_PROVISIONER_PASSWORD": pg._password,
        "POC_APP_PASSWORD": ledger._PASSWORD,
    }
    done = subprocess.run([sys.executable, "worker.py", *map(str, args)], cwd=ROOT, env=env, timeout=90)
    assert done.returncode == -signal.SIGKILL


@pytest.mark.parametrize("point", ["after_clone", "mid_reassign", "before_ready"])
def test_b12_b21_kill_during_copy(pg, deliver, copy_of, work, point):
    before = leftovers()
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, point, "run", op)
    assert deliver(op) == "succeeded"
    submit.cleanup(pg)
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert leftovers() - before == {("db", snap), ("role", snap)}
    run_sql(work.env, "SELECT 1")
    copy_of(work)


def test_b21_kill_during_restore_leaves_nothing_after_cleanup(pg, send, work):
    assert send(work) == "succeeded"
    before = leftovers()
    kill_worker(pg, "mid_reassign", "restore", work.attempt)
    assert leftovers() != before
    submit.cleanup(pg)
    assert leftovers() == before


def test_b21_recover_releases_killed_archive(pg, work):
    kill_worker(pg, "after_freeze", "archive", work.name)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    submit.recover(pg)
    run_sql(work.env, "SELECT 1")


def test_b21_recover_repeats_lost_unfreeze(pg, send, work, monkeypatch):
    original = snapshot.unfreeze

    def lost(*args):
        monkeypatch.setattr(snapshot, "unfreeze", original)
        raise psycopg.OperationalError("control channel is down")

    monkeypatch.setattr(snapshot, "unfreeze", lost)
    assert send(work) == "succeeded"
    submit.recover(pg)
    run_sql(work.env, "SELECT 1")


def test_b21_recover_keeps_running_operation_frozen(pg, deliver, work):
    op = submit.accept(pg, work.attempt, "k1")
    kill_worker(pg, "after_freeze", "run", op)
    submit.recover(pg)
    with pytest.raises(psycopg.OperationalError):
        student(work.env).close()
    assert deliver(op) == "succeeded"


def test_b20_persistent_error_ends_in_clean_failure(pg, deliver, work, monkeypatch):
    calls = []

    def broken(*args):
        calls.append(args)
        raise OSError("storage is read only")

    monkeypatch.setattr(submit, "take", broken)
    op = submit.accept(pg, work.attempt, "k1")
    for _ in range(2):
        with pytest.raises(OSError):
            deliver(op)
    assert deliver(op) == "failed"
    assert len(calls) == 3
    assert_clean_failure(work)


def test_b22_partial_drop_on_reset_keeps_working_environment(reset, work):
    # грант на чужом объекте не даёт удалить роль после того, как база уже удалена
    with cluster.admin() as conn:
        conn.execute(f"GRANT TEMPORARY ON DATABASE postgres TO {work.env.role}")
    try:
        with contextlib.suppress(psycopg.Error):
            reset(work, 1)
        db, generation = ledger.environment(work.name)
        assert db_exists(db)
        assert generation == 2
    finally:
        with cluster.admin() as conn:
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [work.env.role]).fetchone():
                conn.execute(f"REVOKE TEMPORARY ON DATABASE postgres FROM {work.env.role}")


@pytest.mark.parametrize("busy", [False, True])
def test_n07_explicit_transaction_blocks_accept(pg, work, busy):
    with student(work.env, autocommit=False) as conn:
        conn.execute("SELECT 1")
        running = None
        if busy:
            running = Background(lambda: conn.execute("SELECT pg_sleep(3) /* n07 */"))
            wait_active(work.env.db, "n07")
        try:
            with pytest.raises(submit.Conflict, match="session_open"):
                submit.accept(pg, work.attempt, "k1")
        finally:
            if running:
                assert running.wait().error is None
        conn.rollback()


def test_n07_single_statement_does_not_block_accept(pg, work):
    running = Background(lambda: run_sql(work.env, "SELECT pg_sleep(2) /* n07s */"))
    wait_active(work.env.db, "n07s")
    submit.accept(pg, work.attempt, "k1")
    assert running.wait().error is None
