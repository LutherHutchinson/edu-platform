"""Клиент, не читающий ответ сервера, и удаление чужих баз."""

import contextlib
import secrets
import sys
import time

import cluster
import psycopg
import pytest
import submit
from conftest import Background, assert_clean_failure, db_exists, leftovers, run_sql, student
from psycopg import sql

LARGE_RESULT = b"SELECT repeat('x', 100000) FROM generate_series(1, 2000)"
STALL_TIMEOUT = 90


def backend(pid):
    query = "SELECT wait_event FROM pg_stat_activity WHERE pid = %s"
    with cluster.admin() as conn:
        return conn.execute(query, [pid]).fetchone()


def probe_drop():
    """Удаление пустой базы: зависает, только если кто-то в кластере не принимает барьер."""
    name = sql.Identifier(f"probe_{secrets.token_hex(8)}")
    with cluster.admin() as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))

    def drop():
        with cluster.admin() as conn:
            conn.execute(sql.SQL("DROP DATABASE {}").format(name))

    return Background(drop)


def stalled_probe():
    # буферы между сервером и клиентом заполняются неравномерно, по ClientWrite этого не видно
    deadline = time.monotonic() + STALL_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(2)
        probe = probe_drop()
        probe.join(5)
        if probe.is_alive():
            return probe
    raise AssertionError("client did not stall the server")


@contextlib.contextmanager
def not_reading(conn):
    pid = conn.info.backend_pid
    probe = None
    try:
        conn.pgconn.send_query(LARGE_RESULT)
        conn.pgconn.flush()
        probe = stalled_probe()
        assert backend(pid) == ("ClientWrite",)
        yield conn
    finally:
        cluster.disconnect(conn)
        conn.close()
        if probe:
            probe.wait(60)


@pytest.fixture
def stalled(pg):
    with not_reading(student(pg.create_env())) as conn:
        yield conn


def completed(call, conn):
    run = Background(call)
    run.join(40)
    hung = run.is_alive()
    if hung:
        # разрыв сокета отпускает зависший вызов, иначе он помешает следующим тестам
        cluster.disconnect(conn)
        run.wait(120)
    assert not hung, "call waits for a client that does not read"
    assert run.error is None
    return run.result


def assert_gone(pid):
    deadline = time.monotonic() + 5
    while backend(pid):
        assert time.monotonic() < deadline, "stalled backend is alive"
        time.sleep(0.1)


def test_p1_stalled_client_does_not_stop_reset(reset, work, stalled):
    new = completed(lambda: reset(work, 1), stalled)
    assert_gone(stalled.info.backend_pid)
    assert not db_exists(work.env.db)
    run_sql(new, "SELECT 1")


def test_p1_stalled_client_does_not_stop_archive(archive, reopen, work, stalled):
    snap = completed(lambda: archive(work), stalled)
    assert_gone(stalled.info.backend_pid)
    run_sql(reopen(work, snap), "SELECT 1")


def test_p1_stalled_client_does_not_stop_cleanup(pg, work):
    submit.cleanup(pg)
    snap = submit.take(pg, work.env.db)
    with not_reading(student(pg.create_env())) as conn:
        completed(lambda: submit.cleanup(pg), conn)
        assert_gone(conn.info.backend_pid)
    assert not db_exists(snap)


def test_p1_stalled_client_does_not_stop_refused_submission(pg, send, work):
    run_sql(work.env, "CREATE UNLOGGED TABLE agro.draft (id int)")
    submit.cleanup(pg)
    attacker = pg.create_env()
    before = leftovers()
    with not_reading(student(attacker)) as conn:
        assert completed(lambda: send(work), conn) == "failed"
        assert leftovers() == before
    assert_clean_failure(work)


def test_p1_watcher_error_does_not_stop_reset(pg, reset, work, stalled, monkeypatch):
    original = pg.provisioner
    failures = []

    def flaky(*args):
        if not failures and sys._getframe(1).f_code.co_name == "_watch_blockers":
            failures.append(True)
            raise psycopg.OperationalError("injected")
        return original(*args)

    monkeypatch.setattr(pg, "provisioner", flaky)
    new = completed(lambda: reset(work, 1), stalled)
    assert failures
    run_sql(new, "SELECT 1")


def test_p1_other_sessions_survive(pg, reset, work, stalled):
    bystander = pg.create_env()
    with student(bystander, autocommit=False) as conn:
        conn.execute("SELECT 1")
        completed(lambda: reset(work, 1), stalled)
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_p1_stalled_client_is_kept_without_drop(send, work, stalled):
    assert send(work) == "succeeded"
    assert backend(stalled.info.backend_pid) == ("ClientWrite",)


def test_p1_stalled_platform_client_is_not_terminated(reset, work):
    with not_reading(cluster.admin()) as conn:
        run = Background(lambda: reset(work, 1))
        run.join(15)
        seen = backend(conn.info.backend_pid)
        cluster.disconnect(conn)
        run.wait(120)
    assert seen == ("ClientWrite",)
    assert run.error is None
