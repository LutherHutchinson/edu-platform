"""Воспроизведение замечаний P1 итогового ревью."""

import contextlib
import subprocess
import time

import cluster
import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import Background, db_exists, leftovers, log_count, make_log, run_sql, spy, student

INSERT = "INSERT INTO agro.log VALUES (1)"
SLOW_VACUUM = (
    "ALTER TABLE agro.reading SET (autovacuum_vacuum_threshold = 0, autovacuum_vacuum_scale_factor = 0,"
    " autovacuum_vacuum_cost_delay = 100, autovacuum_vacuum_cost_limit = 1)"
)


@pytest.fixture
def fast_autovacuum(pg):
    with cluster.admin() as conn:
        conn.execute("ALTER SYSTEM SET autovacuum_naptime = '1s'")
        conn.execute("SELECT pg_reload_conf()")
        yield
        conn.execute("ALTER SYSTEM RESET autovacuum_naptime")
        conn.execute("SELECT pg_reload_conf()")


def wait_autovacuum(db):
    query = "SELECT 1 FROM pg_stat_activity WHERE datname = %s AND backend_type = 'autovacuum worker'"
    deadline = time.monotonic() + 90
    with cluster.admin() as conn:
        while not conn.execute(query, [db]).fetchone():
            assert time.monotonic() < deadline, "autovacuum worker did not start"
            time.sleep(0.05)


def test_p1_1_reset_survives_autovacuum(pg, work, fast_autovacuum):
    run_sql(work.env, SLOW_VACUUM, "UPDATE agro.reading SET value = value + 1")
    wait_autovacuum(work.env.db)
    new = submit.reset(pg, work.name, 1)
    assert run_sql(new, "SELECT 1") == [(1,)]
    assert not db_exists(work.env.db)


def test_p1_1_failed_drop_keeps_old_environment(pg, work):
    before = leftovers()
    with cluster.admin(work.env.db):
        with pytest.raises(psycopg.Error):
            submit.reset(pg, work.name, 1)
    assert run_sql(work.env, "SELECT 1") == [(1,)]
    assert ledger.environment(work.name) == (work.env.db, 1)
    assert leftovers() == before


def test_p1_2_commit_requires_own_freeze(pg, work):
    op = submit.accept(pg, work.attempt, "k1")
    snap = submit.take(pg, work.env.db)
    with pytest.raises(submit.Conflict):
        submit.commit(op, snap)
    assert ledger.submissions(work.attempt) == []


def drop_operation_lock():
    query = "SELECT pg_terminate_backend(pid, 1000) FROM pg_locks WHERE locktype = 'advisory' AND granted"
    with cluster.admin(cluster.PLATFORM_DB) as conn:
        assert conn.execute(query).fetchall() == [(True,)]


def test_p1_2_superseded_worker_cannot_change_submission(pg, work, monkeypatch):
    make_log(work.env)
    op = submit.accept(pg, work.attempt, "k1")
    second = []

    def supersede(*args):
        if second:
            return
        second.append(None)
        drop_operation_lock()
        second[0] = submit.run(pg, op)
        run_sql(work.env, INSERT)

    spy(monkeypatch, "take", before=supersede)
    with contextlib.suppress(psycopg.Error, submit.Conflict, snapshot.SnapshotError):
        submit.run(pg, op)
    assert second == ["succeeded"]
    [(_, _, snap)] = ledger.submissions(work.attempt)
    assert ledger.rows("SELECT ref FROM artifact WHERE attempt = %s", work.attempt) == [(snap,)]
    assert log_count(submit.check_copy(pg, work.attempt).db) == 0
    run_sql(work.env, INSERT)


def test_p1_4_write_after_failed_commit_is_not_lost(pg, work, monkeypatch):
    make_log(work.env)
    op = submit.accept(pg, work.attempt, "k1")
    original = submit.commit
    calls = []

    def blip(*args, **kw):
        calls.append(args)
        if len(calls) == 1:
            raise psycopg.OperationalError("platform database is down")
        return original(*args, **kw)

    monkeypatch.setattr(submit, "commit", blip)
    with pytest.raises(psycopg.OperationalError):
        submit.run(pg, op)
    accepted = []
    with contextlib.suppress(psycopg.Error):
        run_sql(work.env, INSERT)
        accepted.append(1)
    assert submit.run(pg, op) == "succeeded"
    assert log_count(submit.check_copy(pg, work.attempt).db) == len(accepted)


def signal_backend(name, pid):
    cmd = ["docker", "compose", "-f", str(snapshot.COMPOSE), "exec", "-T", "-u", "root", "pg"]
    subprocess.run([*cmd, "kill", name, str(pid)], check=True)


@contextlib.contextmanager
def stalled_login(env):
    """Вход, остановленный после проверки LOGIN и до того, как он занял базу."""
    # без фильтра по типу можно остановить autovacuum launcher и ничего не проверить
    waiting = (
        "SELECT l.pid FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
        " WHERE NOT l.granted AND l.relation = 'pg_database'::regclass AND a.backend_type = 'client backend'"
    )
    pid = None
    try:
        with cluster.admin() as conn, conn.transaction():
            conn.execute("LOCK TABLE pg_catalog.pg_database IN ACCESS EXCLUSIVE MODE")
            login = Background(lambda: student(env, connect_timeout=60))
            deadline = time.monotonic() + 10
            # внутри транзакции pg_stat_activity отдаётся из кэша, без сброса новый backend не виден
            while not (conn.execute("SELECT pg_stat_clear_snapshot()") and (row := conn.execute(waiting).fetchone())):
                assert time.monotonic() < deadline, "login did not reach the lock"
                time.sleep(0.05)
            pid = row[0]
            signal_backend("-STOP", pid)

        def resume():
            nonlocal pid
            signal_backend("-CONT", pid)
            pid = None
            return login.wait()

        yield resume
    finally:
        if pid:
            signal_backend("-CONT", pid)


def test_p1_6_login_before_database_is_taken_cannot_write(pg, work):
    make_log(work.env)
    token = "00000000-0000-0000-0000-000000000006"
    with stalled_login(work.env) as resume:
        snapshot.freeze(pg, work.env.db, token)
        try:
            login = resume()
            assert "does not exist" in str(login.error)
            assert log_count(work.env.db) == 0
        finally:
            snapshot.unfreeze(pg, work.env.db, token)
