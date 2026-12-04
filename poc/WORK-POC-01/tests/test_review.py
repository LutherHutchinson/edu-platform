import dataclasses
import threading

import caller
import cluster
import pytest
import runner
from conftest import counter, make_counter

UPDATE = "UPDATE agro.counter SET n = n + 1"
SWALLOW_CANCEL = "DO $$ BEGIN PERFORM pg_sleep(8); EXCEPTION WHEN query_canceled THEN PERFORM pg_sleep(8); END $$"


class Link:
    """Связь вызывающей стороны с runner, которую можно оборвать."""

    def __init__(self, svc, delivered=True, reachable=True):
        self.svc = svc
        self.delivered = delivered
        self.reachable = reachable
        self.runs = 0
        self.checks = 0

    def execute(self, req, token):
        self.runs += 1
        if self.delivered:
            self.svc.execute(req, token)
        raise ConnectionError("response lost")

    def get(self, execution_id, token):
        self.checks += 1
        if not self.reachable:
            raise ConnectionError("runner unavailable")
        return self.svc.get(execution_id, token)


@pytest.mark.parametrize(
    ("delivered", "reachable", "status", "updates"),
    [(True, True, "succeeded", 1), (False, True, "unknown", 0), (True, False, "unknown", 1)],
    ids=["response-lost", "request-lost", "runner-unavailable"],
)
def test_ac_007_11_caller_only_reconciles(svc, env, make_request, make_token, delivered, reachable, status, updates):
    make_counter(env)
    req = make_request(env, UPDATE)
    link = Link(svc, delivered, reachable)

    assert caller.execute(link, req, make_token(req)).status == status
    assert (link.runs, link.checks) == (1, 1)
    assert counter(env) == updates


def test_execution_id_bound_to_database(pg, svc, env, make_request, make_token):
    other = pg.create_env()
    svc.register(other)
    make_counter(other)
    first = make_request(env, "SELECT value FROM agro.canary")
    svc.execute(first, make_token(first))

    foreign = make_request(other, UPDATE, execution_id=first.execution_id)
    with pytest.raises(runner.Rejected):
        svc.execute(foreign, make_token(foreign))
    assert counter(other) == 0
    assert svc.execute(first, make_token(first)).rows == [(f"canary-{env.db}",)]


def test_execution_id_bound_to_generation(svc, env, make_request, make_token):
    make_counter(env)
    first = make_request(env, UPDATE)
    svc.execute(first, make_token(first))

    newer = dataclasses.replace(env, generation=env.generation + 1)
    svc.register(newer)
    again = make_request(newer, UPDATE, execution_id=first.execution_id)
    with pytest.raises(runner.Rejected):
        svc.execute(again, make_token(again))
    assert counter(env) == 1


def test_c13_late_result_of_old_generation_dropped(pg, svc, env, make_request, make_token, monkeypatch):
    received, release = threading.Event(), threading.Event()
    run = svc._run

    def hold(*args):
        result = run(*args)
        received.set()
        release.wait(timeout=15)
        return result

    monkeypatch.setattr(svc, "_run", hold)
    req = make_request(env, "SELECT value FROM agro.canary")
    results = []
    thread = threading.Thread(target=lambda: results.append(svc.execute(req, make_token(req))))
    thread.start()
    assert received.wait(timeout=10)

    new = pg.reset_env(env)
    svc.register(new, replaces=env)
    release.set()
    thread.join(timeout=10)

    assert results == [runner.Result("unknown")]
    with pytest.raises(runner.Rejected):
        svc.get(req.execution_id, make_token(req))
    reused = make_request(new, "SELECT 1", execution_id=req.execution_id)
    with pytest.raises(runner.Rejected):
        svc.execute(reused, make_token(reused))
    with pytest.raises(runner.Rejected):
        svc.get(req.execution_id, make_token(reused))


def _raise(pid, db):
    raise cluster.psycopg.OperationalError("runner_ctl unavailable")


@pytest.mark.parametrize("terminate", [_raise, lambda pid, db: False], ids=["error", "not-confirmed"])
def test_b10_failed_terminate_is_unknown(svc, env, make_request, make_token, monkeypatch, terminate):
    monkeypatch.setattr(cluster, "terminate_backend", terminate)
    req = make_request(env, SWALLOW_CANCEL, timeout_ms=1000)
    result = []
    thread = threading.Thread(target=lambda: result.append(svc.execute(req, make_token(req))), daemon=True)
    thread.start()
    thread.join(timeout=5)

    assert not thread.is_alive(), "runner waits for the query to finish"
    assert result[0].status == "unknown"
    assert result[0].error == "terminate_failed"


@pytest.fixture
def done(svc, env, make_request, make_token):
    req = make_request(env, "SELECT value FROM agro.canary")
    svc.execute(req, make_token(req))
    return req


def test_get_returns_own_result(svc, env, done, make_token):
    assert svc.get(done.execution_id, make_token(done)).rows == [(f"canary-{env.db}",)]


def test_get_unknown_execution(svc, env, make_request, make_token):
    req = make_request(env, "SELECT 1")
    assert svc.get(req.execution_id, make_token(req)) is None


@pytest.mark.parametrize(
    "override",
    [
        {"audience": "other"},
        {"expires_at": 0},
        {"db_name": "env_other"},
        {"execution_id": "other"},
        {"generation": 0},
        {"sign_key": b"forged" * 6},
    ],
    ids=["audience", "expired", "db", "execution", "generation", "signature"],
)
def test_get_bad_capability_rejected(svc, done, make_token, override):
    with pytest.raises(runner.Rejected):
        svc.get(done.execution_id, make_token(done, **override))


def test_get_foreign_environment_rejected(pg, svc, done, make_request, make_token):
    other = pg.create_env()
    svc.register(other)
    foreign = make_request(other, "SELECT 1", execution_id=done.execution_id)
    with pytest.raises(runner.Rejected):
        svc.get(done.execution_id, make_token(foreign))


def test_ac_007_11_rejected_reconcile_is_unknown(svc, env, make_request, make_token):
    make_counter(env)
    req = make_request(env, UPDATE)
    link = Link(svc)
    link.get = lambda execution_id, token: svc.get(execution_id, "forged")

    assert caller.execute(link, req, make_token(req)).status == "unknown"
    assert link.runs == 1
    assert counter(env) == 1
