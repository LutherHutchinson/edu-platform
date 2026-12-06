"""Режим Session и лимиты (WORK-M1A-001, срез 4)."""

import time
from uuid import uuid4

import pytest
from runner_support import (
    LIMITS,
    call,
    cap,
    close_session,
    get,
    in_session,
    open_session,
    poll,
    rows_of,
    run,
    session_cap,
)
from test_runner_stop import cancel, sessions, start, usable, wait_until


def count(prov, env):
    return rows_of(prov, env, "SELECT count(*) FROM sink")[0][0]


def result(res):
    return res[1][1]


# F-RUN-16
def test_session_commands_share_one_transaction(serve, env, prov):
    url = serve()
    sid, opened = open_session(url, env)

    assert opened == (201, {"session_id": sid, "status": "open"})
    in_session(url, env, sid, "BEGIN")
    in_session(url, env, sid, "INSERT INTO sink VALUES (1)")
    inside = result(in_session(url, env, sid, "SELECT count(*) FROM sink"))
    outside = result(run(url, env, "SELECT count(*) FROM sink"))
    in_session(url, env, sid, "ROLLBACK")
    after = result(in_session(url, env, sid, "SELECT count(*) FROM sink"))

    assert inside["rows"] == [[1]]
    assert outside["rows"] == [[0]]
    assert after["rows"] == [[0]]
    assert count(prov, env) == 0


def test_committed_changes_of_a_session_are_visible_outside(serve, env, prov):
    url = serve()
    sid, _ = open_session(url, env)

    for sql in ["BEGIN", "INSERT INTO sink VALUES (7)", "COMMIT"]:
        in_session(url, env, sid, sql)

    assert count(prov, env) == 1


def test_closing_a_session_rolls_back_the_open_transaction(serve, env, prov):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN")
    in_session(url, env, sid, "INSERT INTO sink VALUES (1)")

    status, data = close_session(url, env, sid)

    assert (status, data) == (200, {"session_id": sid, "status": "closed"})
    assert count(prov, env) == 0
    assert wait_until(lambda: not sessions(prov, env))
    assert in_session(url, env, sid, "SELECT 1")[1][0] == 409


def test_open_session_is_idempotent_and_bound(serve, env):
    url = serve()
    sid, _ = open_session(url, env)

    again = open_session(url, env, sid=sid)
    other = open_session(url, env, sid=sid, generation=2)

    assert again[1] == (200, {"session_id": sid, "status": "open"})
    assert other[1] == (409, {"error": "binding_conflict"})


def test_session_of_another_binding_looks_unknown(serve, env, make_env):
    url = serve()
    sid, _ = open_session(url, env)
    other_env = make_env()

    wrong_db = in_session(url, other_env, sid, "SELECT 1")[1]
    missing = in_session(url, env, str(uuid4()), "SELECT 1")[1]
    closed = call(url, "DELETE", f"/v1/sessions/{sid}", session_cap(sid, env, generation=2))
    # запрос с новым номером поколения поднимает планку базы, поэтому он идёт последним
    wrong_gen = in_session(url, env, sid, "SELECT 1", generation=2)[1]

    assert wrong_gen == wrong_db == missing == closed == (404, {"error": "not_found"})


def test_session_capability_must_match_the_request(serve, env):
    url = serve()
    sid = str(uuid4())
    data = {"session_id": sid, "db_name": env, "generation": 1}

    bad = call(url, "POST", "/v1/sessions", session_cap(str(uuid4()), env), data)
    none = call(url, "POST", "/v1/sessions", None, data)

    assert bad == (403, {"error": "capability_mismatch"})
    assert none[0] == 401


def test_unreachable_cluster_does_not_open_a_session(serve, env):
    url = serve(port=1)

    _, res = open_session(url, env)

    assert res == (503, {"error": "unavailable"})


# F-RUN-17
def test_second_command_of_a_busy_session_is_refused(serve, env):
    url = serve()
    sid, _ = open_session(url, env)
    first, _ = in_session(url, env, sid, "SELECT pg_sleep(1.5)", wait_ms=0)

    second = in_session(url, env, sid, "SELECT 1")[1]
    closing = close_session(url, env, sid)
    done = poll(url, env, first)[1]
    third = in_session(url, env, sid, "SELECT 2")[1]

    assert second == (409, {"error": "session_busy"})
    assert closing == (409, {"error": "session_busy"})
    assert done["status"] == "succeeded"
    assert third[0] == 200


# F-RUN-18
def test_idle_session_expires_and_rolls_back(serve, env, prov):
    url = serve(session_ttl=0.5)
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN")
    in_session(url, env, sid, "INSERT INTO sink VALUES (1)")

    time.sleep(1.5)
    assert in_session(url, env, sid, "SELECT 1")[1] == (409, {"error": "session_expired"})
    status, data = close_session(url, env, sid)

    assert (status, data["status"]) == (200, "expired")
    assert count(prov, env) == 0
    assert wait_until(lambda: not sessions(prov, env))


def test_active_session_does_not_expire(serve, env):
    url = serve(session_ttl=1.0)
    sid, _ = open_session(url, env)

    for _ in range(6):
        assert in_session(url, env, sid, "SELECT 1")[1][0] == 200
        time.sleep(0.3)


def test_timeout_inside_a_session_keeps_the_session(serve, env):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN")

    eid, _ = in_session(url, env, sid, "SELECT pg_sleep(30)", wait_ms=0, limits={**LIMITS, "timeout_ms": 500})
    waited = poll(url, env, eid)
    in_session(url, env, sid, "ROLLBACK")
    after = result(in_session(url, env, sid, "SELECT 1"))

    assert waited[1]["status"] == "cancelled"
    assert after["rows"] == [[1]]


def test_terminated_session_is_lost_and_frees_the_environment(serve, env, prov):
    url = serve()
    sid, _ = open_session(url, env)
    swallow = (
        "DO $$ BEGIN LOOP BEGIN PERFORM pg_sleep(0.2); EXCEPTION WHEN query_canceled THEN NULL; END; END LOOP; END $$"
    )

    eid, _ = in_session(url, env, sid, swallow, wait_ms=0, limits={**LIMITS, "timeout_ms": 500})
    _, data = poll(url, env, eid)

    assert (data["status"], data["error"]["code"]) == ("unknown", "terminated")
    assert in_session(url, env, sid, "SELECT 1")[1] == (409, {"error": "session_unavailable"})
    assert wait_until(lambda: not sessions(prov, env))
    assert usable(url, env)


def test_restart_loses_sessions_and_stops_their_backends(serve, env, prov, tmp_path):
    path = tmp_path / "shared.sqlite"
    first = serve(path=path)
    sid, _ = open_session(first, env)
    in_session(first, env, sid, "BEGIN")
    assert sessions(prov, env)

    second = serve(path=path)

    assert in_session(second, env, sid, "SELECT 1")[1] == (409, {"error": "session_unavailable"})
    assert wait_until(lambda: not sessions(prov, env))


# F-RUN-19
def test_limit_of_running_requests_answers_429_and_others_stay_available(serve, env, make_env):
    url = serve(max_running=2)
    other = make_env()
    first = start(url, env, "SELECT pg_sleep(30)")
    second = start(url, other, "SELECT pg_sleep(30)")

    refused = run(url, env, "SELECT 1")[1]
    state = get(url, first, cap(first, db=env))

    assert refused == (429, {"error": "rate_limited"})
    assert state[0] == 200
    cancel(url, env, first)
    assert wait_until(lambda: usable(url, env))
    cancel(url, other, second)


def test_refused_request_leaves_no_record_and_can_be_repeated(serve, env):
    url = serve(max_running=1)
    first = start(url, env, "SELECT pg_sleep(30)")
    eid = str(uuid4())

    refused = run(url, env, "SELECT 1", eid=eid)[1]
    cancel(url, env, first)
    assert wait_until(lambda: get(url, first, cap(first, db=env))[1]["status"] != "running")
    repeated = run(url, env, "SELECT 1", eid=eid)[1]

    assert refused[0] == 429
    assert (repeated[0], repeated[1]["status"]) == (200, "succeeded")


def test_limit_of_open_sessions(serve, env):
    url = serve(max_sessions=2)
    first, _ = open_session(url, env)
    open_session(url, env)

    refused = open_session(url, env)[1]
    close_session(url, env, first)
    allowed = open_session(url, env)[1]

    assert refused == (429, {"error": "rate_limited"})
    assert allowed[0] == 201


def test_session_command_counts_toward_the_running_limit(serve, env):
    url = serve(max_running=1)
    sid, _ = open_session(url, env)
    first, _ = in_session(url, env, sid, "SELECT pg_sleep(30)", wait_ms=0)

    refused = run(url, env, "SELECT 1")[1]

    assert refused[0] == 429
    cancel(url, env, first)


@pytest.mark.parametrize("path", ["/v1/sessions/not-a-uuid", "/v1/sessions"])
def test_malformed_session_requests_are_refused(serve, env, path):
    url = serve()

    status, _ = call(url, "DELETE", path, session_cap("x", env))

    assert status in (404, 405)
