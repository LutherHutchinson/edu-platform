"""Таймер, отмена и неизвестный исход (WORK-M1A-001, срез 3)."""

import time
from uuid import uuid4

import psycopg
import pytest
from conftest import make_cluster
from proxy import Proxy
from runner_support import LIMITS, call, cap, get, poll, post, rows_of, run

from edu_runner.cluster import Control

LONG = "SELECT pg_sleep(30)"
SWALLOW = "DO $$ BEGIN LOOP BEGIN PERFORM pg_sleep(0.2); EXCEPTION WHEN query_canceled THEN NULL; END; END LOOP; END $$"


def sessions(prov, env):
    with prov.control() as conn:
        return conn.execute("SELECT pid FROM pg_stat_activity WHERE datname = %s", [env]).fetchall()


def wait_until(check, tries=100):
    for _ in range(tries):
        if check():
            return True
        time.sleep(0.1)
    return False


def start(url, env, sql, timeout_ms=60000, eid=None):
    return run(url, env, sql, wait_ms=0, limits={**LIMITS, "timeout_ms": timeout_ms}, eid=eid)[0]


def cancel(url, env, eid):
    return call(url, "POST", f"/v1/executions/{eid}/cancel", cap(eid, db=env))


def usable(url, env):
    return run(url, env, "SELECT 1")[1][0] == 200


# F-RUN-10
def test_runner_timer_stops_the_query_even_if_the_student_disables_the_timeout(serve, env, prov):
    url = serve()
    began = time.monotonic()

    eid = start(url, env, "SET statement_timeout = 0; SELECT pg_sleep(30)", timeout_ms=500)
    _, data = poll(url, env, eid)

    assert time.monotonic() - began < 6
    assert (data["status"], data["error"]["code"]) == ("cancelled", "timeout")
    assert wait_until(lambda: not sessions(prov, env))


def test_timer_ends_a_query_that_swallows_the_cancel(serve, env, prov):
    url = serve()

    eid = start(url, env, SWALLOW, timeout_ms=500)
    _, data = poll(url, env, eid)

    assert (data["status"], data["error"]["code"]) == ("unknown", "terminated")
    assert wait_until(lambda: not sessions(prov, env))
    assert usable(url, env)


def test_own_statement_timeout_of_the_student_is_a_sql_error(serve, env):
    url = serve()

    _, (_, data) = run(url, env, "SET statement_timeout = 200; SELECT pg_sleep(5)")

    assert (data["status"], data["error"]["code"]) == ("sql_error", "57014")


# F-RUN-13
def test_user_cancel_stops_the_running_query(serve, env, prov):
    url = serve()
    eid = start(url, env, LONG)
    assert wait_until(lambda: sessions(prov, env))

    status, data = cancel(url, env, eid)

    assert status == 200
    assert (data["status"], data["error"]["code"]) == ("cancelled", "cancelled")
    assert wait_until(lambda: not sessions(prov, env))


def test_cancel_of_a_finished_execution_returns_the_actual_state(serve, env):
    url = serve()
    eid, _ = run(url, env, "SELECT 1 AS one")

    status, data = cancel(url, env, eid)

    assert (status, data["status"], data["rows"]) == (200, "succeeded", [[1]])


def test_cancel_after_an_earlier_commit_does_not_promise_a_rollback(serve, env, prov):
    url = serve()
    eid = start(url, env, f"BEGIN; INSERT INTO sink VALUES (1); COMMIT; {LONG}")
    time.sleep(0.7)

    _, data = cancel(url, env, eid)

    assert (data["status"], data["error"]["code"]) == ("unknown", "partial")
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(1,)]


def test_cancel_of_foreign_or_unknown_execution_is_not_found(serve, env):
    url = serve()
    eid = start(url, env, LONG)
    unknown = str(uuid4())

    foreign = call(url, "POST", f"/v1/executions/{eid}/cancel", cap(eid, db=env, generation=2))
    missing = call(url, "POST", f"/v1/executions/{unknown}/cancel", cap(unknown, db=env))
    cancel(url, env, eid)

    assert foreign == missing == (404, {"error": "not_found"})


# F-RUN-11
def test_cut_connection_during_update_is_unknown_and_is_not_repeated(serve, env, prov):
    proxy = Proxy(make_cluster().port)
    try:
        url = serve(port=proxy.port)
        run(url, env, "INSERT INTO sink VALUES (1)")
        eid = start(url, env, f"UPDATE sink SET id = id + 100; {LONG}")
        assert wait_until(lambda: sessions(prov, env))
        time.sleep(0.3)

        proxy.cut()
        _, data = poll(url, env, eid)

        assert (data["status"], data["error"]["code"]) == ("unknown", "connection_lost")
        assert wait_until(lambda: usable(url, env))
        assert rows_of(prov, env, "SELECT id FROM sink") == [(1,)]
        assert get(url, eid, cap(eid, db=env))[1]["status"] == "unknown"
    finally:
        proxy.close()


# F-RUN-14
def test_unconfirmed_stop_blocks_only_that_environment_until_confirmed(serve, env, make_env, prov):
    control = Proxy(make_cluster().port)
    control.blackhole = True
    try:
        url = serve(control_port=control.port)
        other = make_env()

        eid = start(url, env, LONG, timeout_ms=500)
        _, data = poll(url, env, eid)
        blocked = run(url, env, "SELECT 1")
        again = post(url, eid, cap(eid, db=env), db_name=env, sql=LONG, wait_ms=0)

        assert (data["status"], data["error"]["code"]) == ("unknown", "stop_unconfirmed")
        assert blocked[1] == (409, {"error": "environment_blocked"})
        assert again[0] == 200
        assert usable(url, other)

        control.blackhole = False
        control.cut()
        assert wait_until(lambda: usable(url, env), tries=100)
    finally:
        control.close()


# F-RUN-15
def test_restart_turns_running_into_unknown_and_stops_the_backend(serve, env, prov, tmp_path):
    path = tmp_path / "shared.sqlite"
    first = serve(path=path)
    eid = start(first, env, LONG)
    assert wait_until(lambda: sessions(prov, env))

    second = serve(path=path)
    status, data = get(second, eid, cap(eid, db=env))

    assert status == 200
    assert (data["status"], data["error"]["code"]) == ("unknown", "runner_restarted")
    assert "rows" not in data
    assert wait_until(lambda: not sessions(prov, env))
    assert wait_until(lambda: usable(second, env))


# граница полномочий учётной записи runner
def test_stop_is_addressed_to_the_pid_in_its_own_environment_only(env, make_env, prov):
    other = make_env()
    ctl = make_cluster().control
    with prov.control(env, user=env, password=_pw(env)) as victim:
        pid = victim.info.backend_pid

        stopped = ctl.stop(pid, other, deadline=3)

        assert stopped is True
        assert victim.execute("SELECT 1").fetchone() == (1,)


def test_stop_ends_a_session_of_the_environment(env, prov):
    ctl = make_cluster().control
    victim = prov.control(env, user=env, password=_pw(env))
    conn = victim.__enter__()
    pid = conn.info.backend_pid

    assert ctl.stop(pid, env, deadline=3) is True
    with pytest.raises(psycopg.OperationalError):
        conn.execute("SELECT 1")


def test_control_account_has_no_access_to_environment_data(env):
    ctl: Control = make_cluster().control

    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(dbname=env, user=ctl.user, password=ctl.password, host=ctl.host, port=ctl.port)
    with psycopg.connect(
        dbname="postgres", user=ctl.user, password=ctl.password, host=ctl.host, port=ctl.port, autocommit=True
    ) as conn:
        for query in ["CREATE DATABASE nope", "CREATE ROLE nope", "SELECT * FROM pg_authid"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(query)


def _pw(env):
    from modules.environments.provisioner import role_password

    return role_password(env)


def test_runner_answers_other_requests_while_a_query_runs(serve, env, make_env):
    url = serve()
    other = make_env()
    eid = start(url, env, "SELECT pg_sleep(3)")

    began = time.monotonic()
    answered = [usable(url, other), get(url, eid, cap(eid, db=env))[1]["status"] == "running"]

    assert all(answered)
    assert time.monotonic() - began < 2
    cancel(url, env, eid)
