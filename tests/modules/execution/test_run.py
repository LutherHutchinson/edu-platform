"""run, get, cancel в режиме Statement на настоящем runner и кластере (WORK-M1A-013, срез 2)."""

import logging
import threading
import time
from uuid import uuid4

import pytest
from concurrency import together
from people import guest
from proxy import Proxy

from modules.audit.models import AuditEvent
from modules.environments.exceptions import Conflict, NotFound, VersionConflict
from modules.execution import commands, queries
from modules.execution.exceptions import IdempotencyMismatch, RateLimited, ValidationError
from modules.execution.models import ExecutionAttempt, ExecutionJob, ExecutionResult

pytestmark = pytest.mark.django_db


def run(env, sql="SELECT 1", key=None, gen=1, who=None):
    return commands.run(who or env.actor, env.ref.uuid, gen, sql, None, key or str(uuid4()))


def settle(env, ref, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ref = queries.get(env.actor, ref.uuid)
        if ref.status not in ("accepted", "running"):
            return ref
        time.sleep(0.1)
    raise AssertionError(ref)


def test_short_query_returns_typed_result_and_is_stored(ready, serve):
    env = ready()
    serve()

    ref = run(env, "SELECT id, n, s FROM t ORDER BY id")

    assert ref.status == "succeeded"
    assert ref.result.rows == [[1, "1.10", "north"], [2, None, None]]
    assert [c["name"] for c in ref.result.columns] == ["id", "n", "s"]
    assert (ref.result.row_count, ref.result.truncated) == (2, False)
    job = ExecutionJob.objects.get(uuid=ref.uuid)
    assert (job.status, job.sql, job.actor_id) == ("succeeded", "SELECT id, n, s FROM t ORDER BY id", env.user.uuid)
    assert ExecutionResult.objects.get(job=job).preview == ref.result.rows
    attempt = ExecutionAttempt.objects.get(job=job)
    assert (attempt.number, attempt.finished_at is not None) == (1, True)


def test_empty_result_keeps_columns(ready, serve):
    env = ready()
    serve()

    ref = run(env, "SELECT id FROM t WHERE false")

    assert ref.status == "succeeded"
    assert (ref.result.rows, ref.result.row_count) == ([], 0)
    assert [c["name"] for c in ref.result.columns] == ["id"]


def test_slow_query_is_accepted_and_finished_by_get(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 100}

    ref = run(env, "SELECT pg_sleep(1), 7 AS x")

    assert ref.status in ("accepted", "running")
    done = settle(env, ref)
    assert done.status == "succeeded"
    assert done.result.rows[0][1] == 7
    assert ExecutionJob.objects.get(uuid=ref.uuid).status == "succeeded"


def test_syntax_error_is_sql_error_with_diagnostics(ready, serve):
    env = ready()
    serve()

    ref = run(env, "SELEC 1")

    assert ref.status == "sql_error"
    assert ref.result.error_code == "42601"
    assert ref.result.error_message


def test_unavailable_runner_is_infra_error_and_the_job_is_recorded(ready, settings):
    env = ready()
    settings.RUNNER_URL = "http://127.0.0.1:1"

    ref = run(env)

    assert ref.status == "infra_error"
    assert ref.result.error_code == "unavailable"
    job = ExecutionJob.objects.get(uuid=ref.uuid)
    assert job.status == "infra_error"
    assert ExecutionAttempt.objects.filter(job=job).count() == 1


def test_result_over_the_limit_is_truncated(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "max_rows": 10}

    ref = run(env, "SELECT id FROM big")

    assert ref.status == "succeeded"
    assert (len(ref.result.rows), ref.result.truncated) == (10, True)


def test_cancel_stops_a_running_query(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 0, "timeout_ms": 20000}
    ref = run(env, "SELECT pg_sleep(30)")
    assert ref.status in ("accepted", "running")

    out = commands.cancel(env.actor, ref.uuid)

    assert out.status == "cancelled"
    assert queries.get(env.actor, ref.uuid).status == "cancelled"


def test_cancel_of_a_finished_run_returns_its_outcome(ready, serve):
    env = ready()
    serve()
    ref = run(env)

    assert commands.cancel(env.actor, ref.uuid).status == "succeeded"


def test_connection_lost_after_sending_is_unknown_and_never_repeated(ready, serve, settings):
    env = ready()
    srv = serve()
    proxy = Proxy(srv.server.server_port)
    settings.RUNNER_URL = f"http://127.0.0.1:{proxy.port}"
    threading.Timer(0.5, proxy.cut).start()
    try:
        ref = run(env, "INSERT INTO sink VALUES (1); SELECT pg_sleep(2)")

        assert ref.status == "unknown"
        settings.RUNNER_URL = srv.url
        end = time.monotonic() + 10
        while time.monotonic() < end and queries.get(env.actor, ref.uuid).status in ("unknown", "running"):
            time.sleep(0.2)
        assert queries.get(env.actor, ref.uuid).status in ("succeeded", "unknown", "cancelled")
        assert proxy.accepted == 1
        assert ExecutionAttempt.objects.filter(job__uuid=ref.uuid).count() == 1
    finally:
        proxy.close()


def test_unknown_run_that_runner_does_not_know_stays_unknown(ready, serve):
    env = ready()
    serve()
    ref = run(env)
    ExecutionJob.objects.filter(uuid=ref.uuid).update(uuid=uuid4(), status="unknown")
    ExecutionResult.objects.all().delete()

    job = ExecutionJob.objects.get(status="unknown")

    assert queries.get(env.actor, job.uuid).status == "unknown"


def test_same_key_and_payload_returns_the_same_run_without_a_second_call(ready, serve):
    env = ready()
    srv = serve()
    proxy = Proxy(srv.server.server_port)
    try:
        import django.conf

        django.conf.settings.RUNNER_URL = f"http://127.0.0.1:{proxy.port}"
        first = run(env, "SELECT 1", key="k")
        second = run(env, "SELECT 1", key="k")

        assert first.uuid == second.uuid
        assert proxy.accepted == 1
        assert ExecutionJob.objects.count() == 1
    finally:
        proxy.close()


def test_same_key_with_other_sql_is_a_mismatch(ready, serve):
    env = ready()
    serve()
    run(env, "SELECT 1", key="k")

    with pytest.raises(IdempotencyMismatch):
        run(env, "SELECT 2", key="k")


@pytest.mark.usefixtures("committed")
def test_two_simultaneous_requests_with_one_key_make_one_run(ready, serve, settings):
    env = ready()
    srv = serve()
    proxy = Proxy(srv.server.server_port)
    settings.RUNNER_URL = f"http://127.0.0.1:{proxy.port}"
    try:
        refs = together(lambda: run(env, "SELECT pg_sleep(0.3), 1", key="same"))

        assert len({r.uuid for r in refs}) == 1
        assert proxy.accepted == 1
        assert ExecutionJob.objects.count() == 1
    finally:
        proxy.close()


def test_runner_limit_gives_rate_limited_and_infra_error(ready, serve):
    env = ready()
    serve(max_running=0)

    with pytest.raises(RateLimited):
        run(env, key="k")

    job = ExecutionJob.objects.get()
    assert job.status == "infra_error"
    assert ExecutionResult.objects.get(job=job).error_code == "rate_limited"


def test_foreign_unknown_guest_and_other_generation_are_refused(ready, serve):
    env, other = ready(), ready()
    serve()

    with pytest.raises(NotFound):
        run(env, who=other.actor)
    with pytest.raises(NotFound):
        commands.run(env.actor, uuid4(), 1, "SELECT 1", None, "k")
    with pytest.raises(NotFound):
        commands.run(guest(), env.ref.uuid, 1, "SELECT 1", None, "k")
    with pytest.raises(VersionConflict):
        run(env, gen=2)
    assert ExecutionJob.objects.count() == 0


def test_not_ready_environment_is_a_conflict(ready, serve):
    from modules.environments.models import Environment

    env = ready()
    serve()
    Environment.objects.filter(uuid=env.ref.uuid).update(status="provisioning")

    with pytest.raises(Conflict):
        run(env)


def test_foreign_run_is_not_found_for_get_and_cancel(ready, serve):
    env, other = ready(), ready()
    serve()
    ref = run(env)

    for call in (queries.get, commands.cancel):
        with pytest.raises(NotFound):
            call(other.actor, ref.uuid)
        with pytest.raises(NotFound):
            call(env.actor, uuid4())
        with pytest.raises(NotFound):
            call(guest(), ref.uuid)


def test_get_of_a_finished_run_does_not_call_the_runner(ready, serve, settings):
    env = ready()
    serve()
    ref = run(env)
    settings.RUNNER_URL = "http://127.0.0.1:1"

    assert queries.get(env.actor, ref.uuid).status == "succeeded"


@pytest.mark.parametrize("sql", ["", "   ", None, 5])
def test_empty_sql_is_refused(ready, sql):
    env = ready()

    with pytest.raises(ValidationError):
        run(env, sql)


@pytest.mark.parametrize("key", ["", " ", "k" * 129, None])
def test_bad_idempotency_key_is_refused(ready, key):
    env = ready()

    with pytest.raises(ValidationError):
        commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", None, key)


def test_session_runs_are_not_available_yet(ready):
    env = ready()

    with pytest.raises(ValidationError):
        commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", uuid4(), "k")


def test_audit_has_ids_but_no_sql_database_names_or_capability(ready, serve, caplog):
    env = ready()
    serve()
    caplog.set_level(logging.DEBUG)
    secret_sql = "SELECT 'needle-literal' AS marker"

    ref = run(env, secret_sql)

    event = AuditEvent.objects.get(action="execution.run")
    assert event.object_uuid == ref.uuid
    dump = repr((event.data, event.reason))
    assert "needle-literal" not in dump and env.db_name not in dump
    result = ExecutionResult.objects.get()
    assert env.db_name not in repr((result.columns, result.error_message))
    assert "needle-literal" not in caplog.text and env.db_name not in caplog.text
    assert "Bearer" not in caplog.text
