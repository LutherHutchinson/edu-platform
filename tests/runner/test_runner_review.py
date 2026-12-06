"""Исправления по независимому ревью WORK-M1A-001."""

import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from conftest import SCRIPT, make_cluster
from proxy import Proxy
from runner_support import (
    LIMITS,
    call,
    cap,
    get,
    in_session,
    open_session,
    poll,
    post,
    rows_of,
    run,
    session_cap,
)
from test_runner_stop import cancel, sessions, start, usable, wait_until

from edu_runner.cluster import Control
from edu_runner.executor import Executor
from edu_runner.registry import Registry
from edu_runner.sessions import SessionError

ROOT = Path(__file__).resolve().parents[2]


# B1
def test_cancel_before_the_backend_is_known_still_stops_the_query(serve, env, prov):
    proxy = Proxy(make_cluster().port, delay=1.0)
    try:
        url = serve(port=proxy.port)
        began = time.monotonic()
        eid = start(url, env, "SELECT pg_sleep(6)", timeout_ms=500)

        _, data = cancel(url, env, eid)

        assert data["status"] == "cancelled"
        assert time.monotonic() - began < 5
        assert wait_until(lambda: not sessions(prov, env))
    finally:
        proxy.close()


@pytest.mark.parametrize("pid", [None, "1", 0, -5, 1.5])
def test_control_refuses_a_pid_that_is_not_a_backend(env, pid):
    ctl = make_cluster().control

    assert ctl.stop(pid, env, 1) is False
    assert ctl.cancel(pid, env, 1) is False


# B2
def test_copy_to_stdout_is_refused_and_frees_the_slot(serve, env):
    url = serve(max_running=1)
    began = time.monotonic()

    eid = start(url, env, "COPY (SELECT generate_series(1, 1000000000)) TO STDOUT", timeout_ms=5000)
    _, data = poll(url, env, eid)

    assert (data["status"], data["error"]["code"]) == ("sql_error", "0A000")
    assert time.monotonic() - began < 5
    assert usable(url, env)


def test_copy_from_stdin_is_refused_and_loads_nothing(serve, env, prov):
    url = serve()

    _, (_, data) = run(url, env, "COPY sink FROM STDIN")

    assert (data["status"], data["error"]["code"]) == ("sql_error", "0A000")
    assert rows_of(prov, env, "SELECT count(*) FROM sink") == [(0,)]


# B3
def test_older_generation_is_refused_once_a_newer_one_is_seen(serve, env, prov):
    url = serve()
    old, (_, first) = run(url, env, "SELECT 1", generation=1)
    prov.drop(env)
    prov.create(env, SCRIPT)

    fresh = run(url, env, "SELECT 2", generation=2)[1]
    stale = run(url, env, "SELECT 3", generation=1)[1]
    previous = get(url, old, cap(old, db=env))

    assert first["status"] == "succeeded"
    assert fresh[0] == 200
    assert stale == (409, {"error": "stale_generation"})
    assert previous == (404, {"error": "not_found"})


def test_older_generation_cannot_open_or_use_a_session(serve, env):
    url = serve()
    old, _ = open_session(url, env, generation=1)
    run(url, env, "SELECT 1", generation=2)

    opened = open_session(url, env, generation=1)[1]
    used = in_session(url, env, old, "SELECT 1", generation=1)[1]

    assert opened == (409, {"error": "stale_generation"})
    assert used == (409, {"error": "stale_generation"})


# M2
def raw(url, head):
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(head.encode())
        return sock.recv(1024).decode(errors="replace")


def post_head(eid, length):
    auth = f"Authorization: Bearer {cap(eid)}"
    return f"POST /v1/executions HTTP/1.1\r\nHost: x\r\n{auth}\r\nContent-Length: {length}\r\n\r\n"


@pytest.mark.parametrize("length", ["-1", "abc"])
def test_invalid_content_length_is_refused(serve, length):
    url = serve()
    eid = str(uuid4())
    head = post_head(eid, length)

    began = time.monotonic()
    answer = raw(url, head)

    assert answer.startswith("HTTP/1.0 400") or answer.startswith("HTTP/1.1 400")
    assert time.monotonic() - began < 3


def test_stalled_client_does_not_hold_the_handler(serve):
    url = serve(server_timeout=0.5)
    eid = str(uuid4())
    head = post_head(eid, 50)

    began = time.monotonic()
    answer = raw(url, head)

    assert time.monotonic() - began < 3
    assert answer == "" or " 408 " in answer


# M3
def test_runner_ceilings_cap_the_limits_of_the_request(serve, env):
    url = serve(ceilings={"timeout_ms": 500, "max_rows": 3, "max_bytes": 100000}, max_wait_ms=300)
    began = time.monotonic()

    eid = start(url, env, "SELECT pg_sleep(30)", timeout_ms=60000)
    _, stopped = poll(url, env, eid)
    _, (_, rows) = run(url, env, "SELECT id FROM big ORDER BY id", limits={**LIMITS, "max_rows": 1000})
    slow_began = time.monotonic()
    _, (slow, _) = run(url, env, "SELECT pg_sleep(2)", wait_ms=60000, limits={**LIMITS, "timeout_ms": 500})

    assert stopped["error"]["code"] == "timeout"
    assert time.monotonic() - began < 8
    assert (rows["row_count"], rows["truncated"]) == (3, True)
    assert time.monotonic() - slow_began < 1.5
    assert slow == 202 or slow == 200


# M4
def test_noncanonical_uuid_is_refused(serve, env):
    url = serve()
    eid = str(uuid4())

    for form in (eid.upper(), eid.replace("-", "")):
        status, data = post(url, form, cap(form, db=env), db_name=env)
        assert (status, data) == (400, {"error": "invalid_request"})
        sid = form
        bad = call(
            url, "POST", "/v1/sessions", session_cap(sid, env), {"session_id": sid, "db_name": env, "generation": 1}
        )
        assert bad == (400, {"error": "invalid_request"})
    assert get(url, eid.upper(), cap(eid.upper(), db=env))[0] == 404


# M5
def test_session_killed_by_the_server_is_unavailable_without_blocking_the_environment(serve, env, prov):
    url = serve()
    sid, _ = open_session(url, env)
    in_session(url, env, sid, "BEGIN")
    with prov.control() as conn:
        conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", [env])
    time.sleep(0.5)

    answer = in_session(url, env, sid, "SELECT 1")[1]

    assert answer == (409, {"error": "session_unavailable"})
    assert usable(url, env)


# M6
def test_failure_in_the_retry_loop_does_not_stop_it(env, tmp_path):
    class Flaky(Registry):
        calls = 0

        def suspects(self):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("boom")
            return super().suspects()

    registry = Flaky(tmp_path / "flaky.sqlite")
    executor = Executor(registry, make_cluster(), retry_every=0.1, session_ttl=0.3)
    try:
        sid = str(uuid4())
        assert executor.sessions.open(sid, (env, 1)) == "created"

        assert wait_until(lambda: registry.session_find(sid).status == "expired", tries=40)
    finally:
        executor.close()


# M7
def test_connections_to_the_cluster_detect_a_dead_peer(env):
    cluster = make_cluster()

    with cluster.connect(env) as conn:
        assert "keepalives=1" in conn.info.dsn
    with cluster.control._connect() as conn:
        assert "keepalives=1" in conn.info.dsn
        assert "tcp_user_timeout" in conn.info.dsn


# M8
def test_late_cancel_cannot_reach_the_next_command_of_the_session(env, tmp_path):
    entered, gate = threading.Event(), threading.Event()

    class SlowControl(Control):
        def cancel(self, pid, name, deadline):
            entered.set()
            gate.wait(10)
            return super().cancel(pid, name, deadline)

    cluster = make_cluster()
    cluster = replace(cluster, control=SlowControl(**cluster.control.__dict__))
    registry = Registry(tmp_path / "late.sqlite")
    executor = Executor(registry, cluster, retry_every=0.2, grace=0.5, deadline=3.0)
    owner = (env, 1)
    sid = str(uuid4())

    def command(sql, timeout_ms):
        eid = str(uuid4())
        registry.reserve(eid, owner)
        req = {
            "execution_id": eid,
            "db_name": env,
            "generation": 1,
            "mode": "session",
            "session_id": sid,
            "sql": sql,
            "limits": {"timeout_ms": timeout_ms, "max_rows": 10, "max_bytes": 1000},
        }
        executor.start(req)
        return eid

    try:
        executor.sessions.open(sid, owner)
        first = command("SELECT pg_sleep(0.5)", 100)
        assert entered.wait(5)
        time.sleep(0.8)

        with pytest.raises(SessionError, match="session_busy"):
            executor.sessions.acquire(sid, owner)
        gate.set()
        assert wait_until(lambda: registry.find(first).status != "running")
        second = command("SELECT 1", 5000)
        executor.wait(second, 5000)

        assert registry.find(second).status == "succeeded"
    finally:
        gate.set()
        executor.close()


# низкая находка: EXPLAIN ANALYZE выполняет команду
def test_explain_analyze_counts_as_a_changing_command(serve, env):
    url = serve()
    eid = start(url, env, "EXPLAIN ANALYZE INSERT INTO sink VALUES (1); SELECT pg_sleep(30)")
    time.sleep(0.7)

    _, data = cancel(url, env, eid)

    assert (data["status"], data["error"]["code"]) == ("unknown", "partial")


# M9
def test_deploy_files_pin_and_limit_the_runner():
    compose = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())
    runner, learning = compose["services"]["runner"], compose["services"]["learning-db"]
    dockerfile = (ROOT / "runner" / "Dockerfile").read_text()
    hba = (ROOT / "deploy" / "learning-pg_hba.conf").read_text()

    assert "healthcheck" in runner and runner["restart"] == "unless-stopped"
    assert runner["mem_limit"] and runner["pids_limit"]
    assert "learning" in runner["networks"] and "learning" in learning["networks"]
    assert "learning" not in compose["services"]["db"].get("networks", [])
    assert "learning" not in compose["services"]["redis"].get("networks", [])
    assert "psycopg[binary]==" in dockerfile
    assert any(line.split()[:3] == ["host", "postgres", "runner_control"] for line in hba.splitlines())
