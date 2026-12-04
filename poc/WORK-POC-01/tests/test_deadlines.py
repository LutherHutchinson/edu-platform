import threading
import time

import cluster
import pytest
from conftest import counter, make_counter, running, student, wait_active, wait_gone
from proxy import BlackholeProxy, MuteProxy

UPDATE = "UPDATE agro.counter SET n = n + 1"
LONG_STUBBORN = (
    "DO $$ BEGIN PERFORM pg_sleep(8) /* stubborn */;"
    f" EXCEPTION WHEN query_canceled THEN PERFORM pg_sleep(30); {UPDATE}; END $$"
)


def start(fn, *args):
    out = []
    thread = threading.Thread(target=lambda: out.append(fn(*args)), daemon=True)
    thread.start()
    return thread, out


@pytest.fixture
def control(monkeypatch):
    proxies = []

    def stall(times):
        proxy = BlackholeProxy("SELECT", times)
        proxies.append(proxy)
        monkeypatch.setattr(cluster, "CONTROL_PORT", proxy.port)
        return proxy

    yield stall
    # закрытие отпускает зависшие сеансы, иначе close runner в teardown не вернётся
    for proxy in proxies:
        proxy.close()


def test_ac_007_07_stalled_control_session_is_abandoned(svc, env, make_request, make_token, control):
    make_counter(env)
    proxy = control(times=2)
    req = make_request(env, LONG_STUBBORN, timeout_ms=1000)
    thread, out = start(svc.execute, req, make_token(req))
    thread.join(timeout=15)

    assert not thread.is_alive(), "execute hangs on a stalled control session"
    assert out[0].status == "unknown"
    assert proxy.seen == 2
    wait_gone(env, "stubborn", timeout=8)
    assert counter(env) == 0


def test_close_returns_while_control_session_stalled(svc, env, make_request, make_token, control):
    proxy = control(times=1000)
    req = make_request(env, LONG_STUBBORN, timeout_ms=1000)
    thread, _ = start(svc.execute, req, make_token(req))
    thread.join(timeout=15)
    assert not thread.is_alive(), "execute hangs on a stalled control session"

    deadline = time.monotonic() + 8
    while proxy.seen < 3:
        assert time.monotonic() < deadline, "retry thread did not issue a control query"
        time.sleep(0.05)
    closer, _ = start(svc.close)
    closer.join(timeout=8)
    assert not closer.is_alive()


def test_b10_lost_response_after_confirmed_stop(make_runner, env, make_request, make_token):
    proxy = MuteProxy("muted")
    try:
        svc = make_runner(env, port=proxy.port)
        req = make_request(env, "SELECT pg_sleep(30) /* muted */", timeout_ms=1000)
        thread, out = start(svc.execute, req, make_token(req))
        thread.join(timeout=10)

        assert not thread.is_alive(), "execute waits for a response that never comes"
        assert out[0].status == "cancelled"
        assert not running(env, "muted")
    finally:
        proxy.close()


def test_stop_ignores_backend_of_another_environment(pg, a, b):
    with student(b) as victim:
        thread = threading.Thread(target=lambda: victim.execute("SELECT pg_sleep(2) /* victim */"))
        thread.start()
        wait_active(b, "victim")

        assert cluster.terminate_backend(victim.info.backend_pid, a.db) is None

        assert running(b, "victim")
        thread.join(timeout=10)
        assert victim.execute("SELECT 1").fetchone() == (1,)
