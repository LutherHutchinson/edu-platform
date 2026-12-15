"""Выпуск capability и клиент runner на настоящем runner (WORK-M1A-013, срез 1)."""

import threading
import time
from uuid import uuid4

import pytest
from django.conf import settings
from proxy import Proxy

from edu_runner.capability import Rejected, verify
from modules.execution.capability import issue
from modules.execution.runner import RunnerClient, RunnerUnavailable

KEY = None


def key():
    return settings.RUNNER_CAPABILITY_KEY.encode()


def request(eid, db, sql="SELECT 1", wait_ms=2000, generation=1):
    return {
        "execution_id": eid,
        "db_name": db,
        "generation": generation,
        "engine": "postgresql",
        "engine_version": "18",
        "mode": "statement",
        "sql": sql,
        "limits": {"timeout_ms": 5000, "max_rows": 100, "max_bytes": 100000},
        "wait_ms": wait_ms,
    }


def test_issued_capability_is_accepted_by_the_runner_verifier():
    eid = str(uuid4())

    claims = verify(issue(key(), db_name="env_0123456789abcdef", generation=3, execution_id=eid), key())

    assert claims["aud"] == "runner"
    assert (claims["execution_id"], claims["db_name"], claims["generation"]) == (eid, "env_0123456789abcdef", 3)
    assert 0 < claims["expires_at"] - time.time() <= 30


def test_session_capability_carries_the_session_not_the_execution():
    sid = str(uuid4())

    claims = verify(issue(key(), db_name="env_0123456789abcdef", generation=1, session_id=sid), key())

    assert claims["session_id"] == sid
    assert "execution_id" not in claims


def test_capability_is_bound_to_the_key_and_the_ttl():
    token = issue(key(), db_name="env_0123456789abcdef", generation=1, execution_id=str(uuid4()), ttl=-1)

    with pytest.raises(Rejected):
        verify(token, key())
    with pytest.raises(Rejected):
        verify(issue(b"x" * 32, db_name="env_0123456789abcdef", generation=1, execution_id=str(uuid4())), key())


def test_execution_goes_through_the_runner_and_is_read_back(runner, database):
    srv, db = runner(), database()
    client = RunnerClient(srv.url, key())
    eid = str(uuid4())

    reply = client.execute(request(eid, db, "SELECT id, n FROM t ORDER BY id"))
    state = client.state(eid, db, 1)

    assert reply.status == 200
    assert reply.body["status"] == "succeeded"
    assert reply.body["rows"] == [[1, "1.10"], [2, None]]
    assert (state.status, state.body["status"]) == (200, "succeeded")


def test_unknown_execution_is_a_reply_not_an_error(runner, database):
    srv, db = runner(), database()
    client = RunnerClient(srv.url, key())
    eid = str(uuid4())

    assert client.state(eid, db, 1).status == 404
    assert client.cancel(eid, db, 1).status == 404


def test_cancel_stops_a_running_query(runner, database):
    srv, db = runner(), database()
    client = RunnerClient(srv.url, key())
    eid = str(uuid4())
    assert client.execute(request(eid, db, "SELECT pg_sleep(30)", wait_ms=0)).status == 202

    reply = client.cancel(eid, db, 1)

    assert reply.body["status"] == "cancelled"


def test_sessions_are_opened_and_closed_through_the_runner(runner, database):
    srv, db = runner(), database()
    client = RunnerClient(srv.url, key())
    sid = str(uuid4())

    opened = client.open_session(sid, db, 1)
    closed = client.close_session(sid, db, 1)

    assert (opened.status, opened.body) == (201, {"session_id": sid, "status": "open"})
    assert (closed.status, closed.body["status"]) == (200, "closed")


def test_refused_connection_means_nothing_was_sent():
    client = RunnerClient("http://127.0.0.1:1", key())

    with pytest.raises(RunnerUnavailable) as err:
        client.execute(request(str(uuid4()), "env_0123456789abcdef"))

    assert err.value.sent is False


def test_connection_lost_after_sending_is_reported_as_sent_and_not_repeated(runner, database):
    srv, db = runner(), database()
    proxy = Proxy(srv.server.server_port)
    try:
        client = RunnerClient(f"http://127.0.0.1:{proxy.port}", key())
        threading.Timer(0.7, proxy.cut).start()

        with pytest.raises(RunnerUnavailable) as err:
            client.execute(request(str(uuid4()), db, "SELECT pg_sleep(3)", wait_ms=5000))

        assert err.value.sent is True
        assert proxy.accepted == 1
    finally:
        proxy.close()


def test_client_does_not_wait_longer_than_the_request_allows(runner, database):
    srv, db = runner(), database()
    proxy = Proxy(srv.server.server_port)
    proxy.blackhole = True
    try:
        client = RunnerClient(f"http://127.0.0.1:{proxy.port}", key(), margin=0.5)
        began = time.monotonic()

        with pytest.raises(RunnerUnavailable) as err:
            client.execute(request(str(uuid4()), db, wait_ms=500))

        assert time.monotonic() - began < 3
        assert err.value.sent is True
    finally:
        proxy.close()


def test_settings_have_the_runner_address_and_the_execution_parameters():
    assert settings.RUNNER_URL.startswith("http://")
    assert {"wait_ms", "timeout_ms", "max_rows", "max_bytes", "capability_ttl", "session_ttl"} <= set(
        settings.EXECUTION
    )
    assert settings.EXECUTION["capability_ttl"] == 30


def test_client_accepts_only_plain_http():
    with pytest.raises(ValueError):
        RunnerClient("https://127.0.0.1:1", key())


def test_capability_lifetime_comes_from_the_settings(monkeypatch, settings):
    from modules.execution import runner

    seen = []
    real = runner.issue
    monkeypatch.setattr(runner, "issue", lambda *a, **kw: seen.append(kw["ttl"]) or real(*a, **kw))
    settings.EXECUTION = {**settings.EXECUTION, "capability_ttl": 7}
    settings.RUNNER_URL = "http://127.0.0.1:1"

    with pytest.raises(RunnerUnavailable):
        runner.client("practice", "postgresql", "18").state(str(uuid4()), "env_0123456789abcdef", 1)

    assert seen == [7]
