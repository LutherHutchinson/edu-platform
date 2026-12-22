"""Исправления по независимому ревью WORK-M1A-013."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from django.db import connection
from proxy import Proxy

from modules.environments.models import Environment, EnvironmentGeneration
from modules.execution import commands, jobs, queries
from modules.execution.contracts import input_error
from modules.execution.exceptions import IdempotencyMismatch, NotFound, Unavailable, ValidationError
from modules.execution.models import ExecutionAttempt, ExecutionJob, ExecutionResult, SQLSession

pytestmark = pytest.mark.django_db


class Fake:
    """Runner, отвечающий заданным кодом и телом: так воспроизводятся прокси и кривые ответы."""

    def __init__(self, status, body):
        reply = body if isinstance(body, bytes) else json.dumps(body).encode()

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(status)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_GET = do_POST = do_DELETE = _answer

            def log_message(self, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake(settings):
    started = []

    def start(status, body):
        item = Fake(status, body)
        started.append(item)
        settings.RUNNER_URL = item.url
        return item

    yield start
    for item in started:
        item.stop()


def run(env, sql="SELECT 1", key="k", session=None):
    return commands.run(env.actor, env.ref.uuid, 1, sql, session, key)


def settle(env, ref, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ref = queries.get(env.actor, ref.uuid)
        if ref.status not in ("accepted", "running", "unknown"):
            return ref
        time.sleep(0.1)
    raise AssertionError(ref)


def gen_uuid(env):
    return EnvironmentGeneration.objects.get(environment__uuid=env.ref.uuid, number=1).uuid


def make_job(env, status="accepted"):
    return ExecutionJob.objects.create(
        actor_id=env.user.uuid, generation_id=gen_uuid(env), sql="SELECT 1", idempotency_key=str(uuid4()),
        payload_hash="h" * 64, status=status,
    )  # fmt: skip


def test_replay_returns_the_run_even_after_the_environment_moved_on(ready, serve):
    env = ready()
    serve()
    first = run(env)
    Environment.objects.filter(uuid=env.ref.uuid).update(status="resetting", current_generation=2)

    assert run(env).uuid == first.uuid


def test_replay_in_a_closed_session_returns_the_original_run(ready, serve):
    env = ready()
    serve()
    sess = commands.open_session(env.actor, env.ref.uuid, 1)
    first = run(env, session=sess.uuid)
    commands.close_session(env.actor, sess.uuid)

    assert run(env, session=sess.uuid).uuid == first.uuid


def test_replay_with_another_sql_is_still_a_mismatch_after_the_environment_moved_on(ready, serve):
    env = ready()
    serve()
    run(env)
    Environment.objects.filter(uuid=env.ref.uuid).update(status="resetting", current_generation=2)

    with pytest.raises(IdempotencyMismatch):
        run(env, "SELECT 2")


def test_replay_of_a_lost_connection_run_does_not_call_the_runner_again(ready, serve, settings):
    env = ready()
    srv = serve()
    proxy = Proxy(srv.server.server_port)
    settings.RUNNER_URL = f"http://127.0.0.1:{proxy.port}"
    threading.Timer(0.5, proxy.cut).start()
    try:
        first = run(env, "SELECT pg_sleep(2)")
        again = run(env, "SELECT pg_sleep(2)")

        assert (first.status, again.uuid, again.status) == ("unknown", first.uuid, "unknown")
        assert proxy.accepted == 1
    finally:
        proxy.close()


@pytest.mark.parametrize("status", [408, 500, 502, 504])
def test_unexpected_runner_codes_leave_the_outcome_unknown(ready, fake, status):
    env = ready()
    fake(status, {"error": "gateway"})

    ref = run(env)

    assert ref.status == "unknown"
    assert ExecutionResult.objects.count() == 0


def test_known_refusal_is_a_final_infra_error(ready, fake):
    env = ready()
    fake(400, {"error": "invalid_request"})

    ref = run(env)

    assert (ref.status, ref.result.error_code) == ("infra_error", "invalid_request")


@pytest.mark.parametrize(
    "body",
    [
        [],
        "text",
        {"status": "succeeded", "rows": "x"},
        {"status": "succeeded", "columns": [], "rows": [], "row_count": "many", "truncated": False},
        {"status": "succeeded", "columns": [], "rows": [], "row_count": 0, "truncated": "no"},
        {"status": "sql_error", "error": "boom"},
        {"status": "bogus"},
    ],
)
def test_malformed_runner_reply_is_unknown_not_a_crash(ready, fake, body):
    env = ready()
    fake(200, body)

    ref = run(env)

    assert ref.status in ("unknown", "sql_error")
    assert ExecutionJob.objects.get(uuid=ref.uuid).status == ref.status
    assert queries.get(env.actor, ref.uuid).status == ref.status


def test_long_error_code_is_cut_to_the_column_size(ready, fake):
    env = ready()
    fake(200, {"status": "sql_error", "error": {"code": "x" * 100, "message": "m"}})

    ref = run(env)

    assert (ref.status, len(ref.result.error_code)) == ("sql_error", 32)


@pytest.mark.parametrize("sql", ["SELECT 1;\x00", "x" * 100_001, "я" * 60_000])
def test_sql_with_a_null_byte_or_over_the_limit_is_refused(ready, sql):
    env = ready()

    with pytest.raises(ValidationError):
        run(env, sql)
    assert ExecutionJob.objects.count() == 0


def test_a_key_with_a_null_byte_is_refused():
    assert input_error("SELECT 1", "a\x00") == "idempotency key is required"


@pytest.mark.parametrize("bad", ["not-a-uuid", 5, None])
def test_non_uuid_identifiers_are_not_found(ready, bad):
    env = ready()

    for call in (
        lambda: queries.get(env.actor, bad),
        lambda: commands.cancel(env.actor, bad),
        lambda: commands.close_session(env.actor, bad),
    ):
        with pytest.raises(NotFound):
            call()


def test_session_given_as_a_string_is_the_same_request_as_a_uuid(ready, serve):
    env = ready()
    serve()
    sess = commands.open_session(env.actor, env.ref.uuid, 1)
    first = run(env, session=sess.uuid)

    assert run(env, session=str(sess.uuid).upper()).uuid == first.uuid


def test_get_with_an_unreachable_runner_marks_open_run_unknown_and_later_finishes_it(ready, serve, settings):
    env = ready()
    srv = serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 100}
    ref = run(env, "SELECT pg_sleep(1), 1")
    settings.RUNNER_URL = "http://127.0.0.1:1"

    assert queries.get(env.actor, ref.uuid).status == "unknown"
    settings.RUNNER_URL = srv.url
    assert settle(env, ref).status == "succeeded"


def test_get_when_the_runner_does_not_know_the_run_is_unknown(ready, serve):
    env = ready()
    serve()
    job = make_job(env)

    assert queries.get(env.actor, job.uuid).status == "unknown"


def test_cancel_when_the_runner_does_not_know_the_run_is_unknown(ready, serve):
    env = ready()
    serve()
    job = make_job(env)

    assert commands.cancel(env.actor, job.uuid).status == "unknown"


def test_cancel_and_close_with_an_unreachable_runner_change_nothing(ready, serve, settings):
    env = ready()
    serve()
    job = make_job(env)
    sess = commands.open_session(env.actor, env.ref.uuid, 1)
    settings.RUNNER_URL = "http://127.0.0.1:1"

    with pytest.raises(Unavailable):
        commands.cancel(env.actor, job.uuid)
    with pytest.raises(Unavailable):
        commands.close_session(env.actor, sess.uuid)

    assert ExecutionJob.objects.get(pk=job.pk).status == "accepted"
    assert SQLSession.objects.get(uuid=sess.uuid).status == "open"


def test_finished_run_is_not_overwritten_and_gets_one_result(ready):
    env = ready()
    job = make_job(env)
    body = {"columns": [], "rows": [], "row_count": 0, "truncated": False}

    jobs.finish(job, "succeeded", body)
    jobs.finish(job, "infra_error", code="late")
    jobs.finish(job, "unknown")

    assert ExecutionJob.objects.get(pk=job.pk).status == "succeeded"
    assert ExecutionResult.objects.filter(job=job).count() == 1
    assert ExecutionAttempt.objects.filter(job=job).count() == 0


def test_whole_flow_works_under_the_application_role(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 100}
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    done = run(env, "SELECT 1", key="a")
    slow = run(env, "SELECT pg_sleep(0.5)", key="b")
    cancelled = commands.cancel(env.actor, run(env, "SELECT pg_sleep(20)", key="c").uuid)
    sess = commands.open_session(env.actor, env.ref.uuid, 1)
    inner = run(env, "SELECT 2", key="d", session=sess.uuid)
    closed = commands.close_session(env.actor, sess.uuid)
    settled = settle(env, slow)

    assert (done.status, cancelled.status, inner.status, closed.status) == (
        "succeeded",
        "cancelled",
        "succeeded",
        "closed",
    )
    assert settled.status == "succeeded"
