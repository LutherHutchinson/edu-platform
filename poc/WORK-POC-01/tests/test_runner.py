import threading
import time
import uuid

import cluster
import psycopg
import pytest
import runner
from conftest import counter, make_counter, student, wait_active
from proxy import CutProxy

UPDATE = "UPDATE agro.counter SET n = n + 1"


@pytest.fixture
def svc(key, env):
    r = runner.Runner(key)
    r.register(env)
    return r


def run_timed(svc, req, token):
    started = time.monotonic()
    result = svc.execute(req, token)
    return result, time.monotonic() - started


def test_runner_executes_valid_request(svc, env, make_request, make_token):
    req = make_request(env, "SELECT count(*) FROM agro.field")
    assert svc.execute(req, make_token(req)) == runner.Result("succeeded", [(20,)])


def test_b09_timer_ignores_session_timeout(svc, env, make_request, make_token):
    req = make_request(env, "SET statement_timeout = 0; SELECT pg_sleep(12)")
    result, spent = run_timed(svc, req, make_token(req))
    assert result.status == "cancelled"
    assert spent < 7


def test_b10_swallowed_cancel_ends_in_terminate(svc, env, make_request, make_token):
    query = "DO $$ BEGIN PERFORM pg_sleep(8); EXCEPTION WHEN query_canceled THEN PERFORM pg_sleep(8); END $$"
    req = make_request(env, query, timeout_ms=1000)
    result, spent = run_timed(svc, req, make_token(req))
    assert result.status == "cancelled"
    assert spent < 4


def test_b11_timer_survives_role_settings(svc, env, make_request, make_token):
    with student(env) as conn:
        conn.execute(f"ALTER ROLE {env.role} SET statement_timeout = 0")
    req = make_request(env, "SELECT pg_sleep(8)", timeout_ms=1000)
    result, spent = run_timed(svc, req, make_token(req))
    assert result.status == "cancelled"
    assert spent < 4


def test_b11_password_change_is_infra_error(pg, svc, env, make_request, make_token):
    with student(env) as conn:
        conn.execute(f"ALTER ROLE {env.role} PASSWORD 'changed-by-student'")
    req = make_request(env, "SELECT 1")
    assert svc.execute(req, make_token(req)).status == "infra_error"

    pg.set_password(env)
    req = make_request(env, "SELECT 1")
    assert svc.execute(req, make_token(req)).status == "succeeded"


@pytest.mark.parametrize(
    "override",
    [
        {"audience": "other"},
        {"expires_at": 0},
        {"db_name": "env_other"},
        {"execution_id": str(uuid.UUID(int=0))},
        {"generation": 0},
        {"sign_key": b"forged" * 6},
    ],
    ids=["audience", "expired", "db", "execution", "generation", "signature"],
)
def test_n14_bad_capability_rejected(svc, env, make_request, make_token, override):
    make_counter(env)
    req = make_request(env, UPDATE)
    with pytest.raises(runner.Rejected):
        svc.execute(req, make_token(req, **override))
    assert counter(env) == 0


def test_n14_stale_generation_rejected(pg, svc, env, make_request, make_token):
    make_counter(env)
    req = make_request(env, UPDATE)
    token = make_token(req)
    svc.register(pg.reset_env(env), replaces=env)
    with pytest.raises(runner.Rejected):
        svc.execute(req, token)


def test_c13_reset_fences_running_query(pg, svc, env, make_request, make_token):
    make_counter(env)
    req = make_request(env, f"SELECT pg_sleep(4) /* c13 */; {UPDATE}", timeout_ms=10000)
    results = []
    thread = threading.Thread(target=lambda: results.append(svc.execute(req, make_token(req))))
    thread.start()
    wait_active(env, "c13")

    new = pg.reset_env(env)
    thread.join(timeout=15)

    assert results[0].status in ("cancelled", "unknown")
    with pytest.raises(psycopg.OperationalError):
        cluster.connect(env.db, env.role, env.password).close()
    with student(new) as conn:
        assert conn.execute("SELECT to_regclass('agro.counter')").fetchone() == (None,)


def test_b15_lost_response_is_unknown_and_not_resent(key, env, make_request, make_token):
    make_counter(env)
    proxy = CutProxy(UPDATE)
    try:
        svc = runner.Runner(key, port=proxy.port)
        svc.register(env)
        req = make_request(env, UPDATE)
        token = make_token(req)
        assert svc.execute(req, token).status == "unknown"
        assert svc.execute(req, token).status == "unknown"
        assert svc.get(req.execution_id).status == "unknown"
        assert proxy.seen == 1
        assert counter(env) == 1
    finally:
        proxy.close()


def test_c16_same_execution_id_runs_once(svc, env, make_request, make_token):
    make_counter(env)
    req = make_request(env, f"SELECT pg_sleep(1) /* c16 */; {UPDATE}")
    token = make_token(req)
    first = threading.Thread(target=svc.execute, args=(req, token))
    first.start()
    wait_active(env, "c16")

    assert svc.execute(req, token).status == "running"
    first.join(timeout=10)
    assert svc.execute(req, token).status == "succeeded"
    assert counter(env) == 1
