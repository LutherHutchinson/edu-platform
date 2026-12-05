import multiprocessing
import threading
import time

import cluster
import pytest
import runner
from conftest import counter, make_counter, running, wait_active, wait_gone
from proxy import CutProxy

UPDATE = "UPDATE agro.counter SET n = n + 1"
SLOW_UPDATE = f"SELECT pg_sleep(4) /* slow */; {UPDATE}"
STUBBORN = (
    "DO $$ BEGIN PERFORM pg_sleep(8) /* stubborn */;"
    f" EXCEPTION WHEN query_canceled THEN PERFORM pg_sleep(3); {UPDATE}; END $$"
)


LONG_UPDATE = f"SELECT pg_sleep(30) /* slow */; {UPDATE}"
LONG_STUBBORN = (
    "DO $$ BEGIN PERFORM pg_sleep(8) /* stubborn */;"
    f" EXCEPTION WHEN query_canceled THEN PERFORM pg_sleep(30); {UPDATE}; END $$"
)


def broken_terminate(pid, db):
    raise cluster.psycopg.OperationalError("runner_ctl unavailable")


def assert_blocked(svc, env, make_request, make_token):
    probe = make_request(env, UPDATE)
    with pytest.raises(runner.Rejected, match="environment_blocked"):
        svc.execute(probe, make_token(probe))


def assert_accepts(svc, env, make_request, make_token):
    probe = make_request(env, "SELECT 1")
    assert svc.execute(probe, make_token(probe)).status == "succeeded"


def test_c13_swap_between_authorization_and_lookup(pg, svc, env, make_request, make_token, monkeypatch):
    req = make_request(env, "SELECT value FROM agro.canary")
    token = make_token(req)
    svc.execute(req, token)
    new = pg.reset_env(env)
    authorize = svc._authorize
    swaps = []

    def authorize_then_swap(*args):
        found = authorize(*args)
        swap = threading.Thread(target=svc.register, args=(new, env))
        swap.start()
        swap.join(timeout=0.5)
        swaps.append((swap, not swap.is_alive()))
        return found

    monkeypatch.setattr(svc, "_authorize", authorize_then_swap)
    try:
        result = svc.execute(req, token)
    except runner.Rejected:
        result = None
    swap, swapped_inside = swaps[0]
    swap.join(timeout=5)

    assert not (swapped_inside and result), "old rows returned after the environment was replaced"
    monkeypatch.undo()
    with pytest.raises(runner.Rejected):
        svc.execute(req, token)


def test_b10_unconfirmed_stop_blocks_environment(svc, env, make_request, make_token, monkeypatch):
    make_counter(env)
    monkeypatch.setattr(cluster, "terminate_backend", broken_terminate)
    req = make_request(env, STUBBORN, timeout_ms=1000)
    assert svc.execute(req, make_token(req)).status == "unknown"

    assert running(env, "stubborn")
    assert_blocked(svc, env, make_request, make_token)
    wait_gone(env, "stubborn")
    # изменение зафиксировано уже после ответа unknown
    assert counter(env) == 1
    assert_accepts(svc, env, make_request, make_token)
    assert counter(env) == 1


def test_reset_unblocks_environment(pg, svc, env, make_request, make_token, monkeypatch):
    make_counter(env)
    monkeypatch.setattr(cluster, "terminate_backend", broken_terminate)
    req = make_request(env, STUBBORN, timeout_ms=1000)
    svc.execute(req, make_token(req))

    new = pg.reset_env(env)
    svc.register(new, replaces=env)
    assert_accepts(svc, new, make_request, make_token)


def test_b15_cut_during_update_stops_orphan(make_runner, env, make_request, make_token):
    make_counter(env)
    proxy = CutProxy("slow", on_request=True)
    try:
        svc = make_runner(env, port=proxy.port)
        req = make_request(env, SLOW_UPDATE)
        token = make_token(req)
        assert svc.execute(req, token).status == "unknown"
        assert not running(env, "slow")
        assert svc.execute(req, token).status == "unknown"
        assert proxy.seen == 1
        assert counter(env) == 0
    finally:
        proxy.close()


def run_in_child(key, registry, env, req, token):
    svc = runner.Runner(key, registry)
    svc.register(env)
    svc.execute(req, token)


def kill_runner_mid_update(key, registry, env, req, token):
    child = multiprocessing.get_context("spawn").Process(target=run_in_child, args=(key, registry, env, req, token))
    child.start()
    try:
        wait_active(env, "slow", timeout=15)
    finally:
        child.kill()
        child.join(timeout=5)


@pytest.mark.parametrize("stoppable", [True, False], ids=["orphan-stopped", "orphan-alive"])
def test_c16_restart_does_not_rerun(key, registry, make_runner, env, make_request, make_token, monkeypatch, stoppable):
    make_counter(env)
    req = make_request(env, SLOW_UPDATE)
    token = make_token(req)
    kill_runner_mid_update(key, registry, env, req, token)
    if not stoppable:
        monkeypatch.setattr(cluster, "terminate_backend", broken_terminate)

    svc = make_runner(env)
    assert svc.get(req.execution_id, token).status == "unknown"
    assert svc.execute(req, token).status == "unknown"
    if not stoppable:
        assert_blocked(svc, env, make_request, make_token)
    wait_gone(env, "slow")
    assert counter(env) == (0 if stoppable else 1)
    assert_accepts(svc, env, make_request, make_token)
    assert counter(env) == (0 if stoppable else 1)


class FlakyTerminate:
    """Канал управления, который не работает заданное число попыток."""

    def __init__(self, failures):
        self.failures = failures
        self.attempts = 0
        self._real = cluster.terminate_backend

    def __call__(self, pid, db):
        self.attempts += 1
        if self.attempts <= self.failures:
            broken_terminate(pid, db)
        return self._real(pid, db)


def test_ac_007_07_stop_is_retried_without_requests(svc, env, make_request, make_token, monkeypatch):
    make_counter(env)
    terminate = FlakyTerminate(failures=2)
    monkeypatch.setattr(cluster, "terminate_backend", terminate)
    req = make_request(env, LONG_STUBBORN, timeout_ms=1000)
    assert svc.execute(req, make_token(req)).status == "unknown"

    wait_gone(env, "stubborn", timeout=5)
    assert terminate.attempts == 3
    assert counter(env) == 0
    assert_accepts(svc, env, make_request, make_token)


def test_ac_007_07_orphan_stopped_after_restart(key, registry, make_runner, env, make_request, make_token, monkeypatch):
    make_counter(env)
    req = make_request(env, LONG_UPDATE)
    kill_runner_mid_update(key, registry, env, req, make_token(req))
    terminate = FlakyTerminate(failures=2)
    monkeypatch.setattr(cluster, "terminate_backend", terminate)

    make_runner(env)

    wait_gone(env, "slow", timeout=5)
    assert counter(env) == 0


def test_close_stops_retries(svc, env, make_request, make_token, monkeypatch):
    terminate = FlakyTerminate(failures=1000)
    monkeypatch.setattr(cluster, "terminate_backend", terminate)
    req = make_request(env, STUBBORN, timeout_ms=1000)
    svc.execute(req, make_token(req))

    svc.close()
    attempts = terminate.attempts
    time.sleep(2.5)
    assert terminate.attempts == attempts
