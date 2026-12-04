import contextlib
import socket
import time

import cluster
import ledger
import psycopg
import pytest
import snapshot
import submit
from conftest import Background, assert_clean_failure, log_count, make_log, run_sql, spy, student, wait_active
from proxy import BlackholeProxy, CutProxy

TOKEN = "00000000-0000-0000-0000-000000000001"
INSERT = "INSERT INTO agro.log VALUES (1)"


@contextlib.contextmanager
def frozen(pg, db):
    snapshot.freeze(pg, db, TOKEN)
    try:
        yield
    finally:
        snapshot.unfreeze(pg, db, TOKEN)


def assert_write_rejected(conn):
    with pytest.raises(psycopg.Error):
        conn.execute(INSERT)


def test_c04_idle_session_cannot_write_after_freeze(pg, work):
    make_log(work.env)
    with student(work.env) as conn:
        conn.execute(INSERT)
        with frozen(pg, work.env.db):
            assert_write_rejected(conn)
            assert log_count(work.env.db) == 1


@pytest.mark.parametrize("drain, expected", [(6.0, 100), (0.3, 0)])
def test_c04_running_write_is_whole_or_absent(pg, store, send, work, monkeypatch, drain, expected):
    make_log(work.env)
    monkeypatch.setattr(snapshot, "DRAIN_TIMEOUT", drain)
    # sleep зависит от строки, иначе планировщик выполнит его один раз
    long = "INSERT INTO agro.log SELECT 1 FROM generate_series(1, 100) g, LATERAL pg_sleep(0.03 + g * 0) /* c04 */"
    writer = Background(lambda: run_sql(work.env, long))
    wait_active(work.env.db, "c04")
    assert writer.is_alive()
    assert send(work) == "succeeded"
    writer.wait()
    assert (writer.error is None) == (expected == 100)
    assert log_count(submit.check_copy(pg, store, work.attempt).db) == expected


def test_c04_ac_009_15_no_commit_after_freeze_confirmed(pg, work):
    make_log(work.env)
    stop = False

    def hammer():
        with contextlib.suppress(psycopg.Error), student(work.env) as conn:
            while not stop:
                conn.execute(INSERT)

    writer = Background(hammer)
    time.sleep(0.3)
    try:
        with frozen(pg, work.env.db):
            at_freeze = log_count(work.env.db)
            time.sleep(0.5)
            assert log_count(work.env.db) == at_freeze
    finally:
        stop = True
        writer.wait()


def test_c05_connect_racing_freeze_leaves_no_writer(pg, work):
    make_log(work.env)
    stop = False

    def reconnect():
        while not stop:
            with contextlib.suppress(psycopg.Error):
                run_sql(work.env, INSERT)

    writers = [Background(reconnect) for _ in range(2)]
    try:
        for _ in range(10):
            time.sleep(0.1)
            with frozen(pg, work.env.db):
                at_freeze = log_count(work.env.db)
                time.sleep(0.2)
                assert log_count(work.env.db) == at_freeze
                with cluster.admin() as conn:
                    assert snapshot.backends(conn, work.env.role) == []
    finally:
        stop = True
        for w in writers:
            w.wait()


def test_c05_login_past_role_check_cannot_write_after_freeze(pg, work):
    make_log(work.env)
    # вход задержан уже после проверки LOGIN, backend ещё не виден в pg_stat_activity по роли
    login = Background(lambda: student(work.env, options="-c post_auth_delay=4", connect_timeout=20))
    time.sleep(1)
    assert login.is_alive()
    try:
        # freeze обязан дождаться такого входа и закрыть его, а не просто отказаться
        with frozen(pg, work.env.db):
            login.wait()
            if login.error is None:
                assert_write_rejected(login.result)
            assert log_count(work.env.db) == 0
    finally:
        login.wait()
        if login.result:
            login.result.close()


def test_n06_student_settings_do_not_bypass_freeze(pg, work):
    make_log(work.env)
    run_sql(work.env, f"ALTER ROLE {work.env.role} SET default_transaction_read_only = off")
    with student(work.env) as conn:
        conn.execute("SET default_transaction_read_only = off")
        with frozen(pg, work.env.db):
            with contextlib.suppress(psycopg.Error):
                conn.execute("SET default_transaction_read_only = off")
            assert_write_rejected(conn)
            with pytest.raises(psycopg.OperationalError):
                student(work.env).close()


def test_n06_new_password_does_not_bypass_freeze(pg, work):
    run_sql(work.env, f"ALTER ROLE {work.env.role} PASSWORD 'changed-by-student'")
    changed = cluster.Env(work.env.db, work.env.role, "changed-by-student")
    run_sql(changed, "SELECT 1")
    with frozen(pg, work.env.db):
        with pytest.raises(psycopg.OperationalError):
            student(changed).close()


def unknown_run(pg, work, make_runner, tmp_path, monkeypatch):
    """Запуск с неизвестным исходом, backend которого runner остановить не может."""
    make_log(work.env)
    proxy = CutProxy("c08", on_request=True)
    execute = make_runner(work.env, tmp_path / "runs.db", port=proxy.port)

    def unreachable(*args):
        raise psycopg.OperationalError("control channel is down")

    monkeypatch.setattr(cluster, "terminate_backend", unreachable)
    sql = "INSERT INTO agro.log SELECT 1 FROM pg_sleep(20) /* c08 */"
    assert execute(sql, timeout_ms=30000).status == "unknown"
    wait_active(work.env.db, "c08")
    return proxy


def test_c08_dump_waits_for_unknown_backend(pg, send, work, make_runner, tmp_path, monkeypatch):
    proxy = unknown_run(pg, work, make_runner, tmp_path, monkeypatch)
    alive = []

    def look(pg, db, path):
        with cluster.admin() as conn:
            alive.extend(snapshot.backends(conn, db))

    dumped = spy(monkeypatch, "dump", before=look)
    try:
        assert send(work) == "succeeded"
    finally:
        proxy.close()
    assert dumped and alive == []


def test_c08_unconfirmed_termination_means_no_dump(pg, send, work, make_runner, tmp_path, monkeypatch):
    proxy = unknown_run(pg, work, make_runner, tmp_path, monkeypatch)
    monkeypatch.setattr(snapshot, "terminate", lambda conn, pid: None)
    monkeypatch.setattr(snapshot, "DRAIN_TIMEOUT", 0.5)
    monkeypatch.setattr(snapshot, "FREEZE_TIMEOUT", 2.0)
    dumped = spy(monkeypatch, "dump")
    try:
        assert send(work) == "failed"
    finally:
        proxy.close()
    assert dumped == []
    assert ledger.submissions(work.attempt) == []


def test_b09_drain_over_limit_fails_submission(pg, send, work, monkeypatch):
    monkeypatch.setattr(snapshot, "terminate", lambda conn, pid: None)
    monkeypatch.setattr(snapshot, "DRAIN_TIMEOUT", 0.5)
    monkeypatch.setattr(snapshot, "FREEZE_TIMEOUT", 2.0)
    writer = Background(lambda: run_sql(work.env, "SELECT pg_sleep(8) /* b09 */"))
    wait_active(work.env.db, "b09")
    assert send(work) == "failed"
    writer.wait()
    assert_clean_failure(work)


def run_with_broken_control(pg, store, work, monkeypatch, port):
    op = submit.accept(pg, work.attempt, "k1")
    healthy = snapshot.PORT
    monkeypatch.setattr(snapshot, "PORT", port)
    monkeypatch.setattr(snapshot, "FREEZE_TIMEOUT", 3.0)
    call = Background(lambda: submit.run(pg, store, op)).wait(30)
    assert (call.error, call.result) == (None, "failed")
    monkeypatch.setattr(snapshot, "PORT", healthy)
    assert submit.run(pg, store, op) == "failed"
    assert_clean_failure(work)


def test_b09_lost_control_requests_fail_submission(pg, store, work, monkeypatch):
    # теряются все запросы списка backend: freeze не должен ждать ответ бесконечно
    proxy = BlackholeProxy("pg_stat_activity", times=1000)
    try:
        run_with_broken_control(pg, store, work, monkeypatch, proxy.port)
    finally:
        proxy.close()
    assert proxy.seen >= 1


def test_b09_closed_control_port_fails_submission(pg, store, work, monkeypatch):
    with socket.create_server((cluster.HOST, 0)) as srv:
        port = srv.getsockname()[1]
    run_with_broken_control(pg, store, work, monkeypatch, port)
