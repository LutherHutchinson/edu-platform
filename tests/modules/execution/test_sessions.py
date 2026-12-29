"""Сессии SQL: одно соединение на транзакцию (WORK-M1A-013, срез 3)."""

import time
from uuid import uuid4

import pytest
from people import guest

from modules.audit.models import AuditEvent
from modules.environments.contracts import ENGINE_VERSIONS, POSTGRESQL
from modules.environments.exceptions import NotFound, VersionConflict
from modules.execution import commands, queries
from modules.execution.exceptions import Conflict, RateLimited, Unavailable
from modules.execution.models import ExecutionJob, SQLSession

pytestmark = pytest.mark.django_db


def open_(env, gen=1, who=None):
    return commands.open_session(who or env.actor, env.ref.uuid, gen)


def run(env, sess, sql):
    return commands.run(env.actor, env.ref.uuid, 1, sql, sess.uuid, str(uuid4()))


def count(env):
    return commands.run(env.actor, env.ref.uuid, 1, "SELECT count(*) FROM sink", None, str(uuid4())).result.rows[0][0]


def test_open_creates_an_open_session_and_an_audit_event(ready, serve):
    env = ready()
    serve()

    sess = open_(env)

    assert sess.status == "open"
    row = SQLSession.objects.get(uuid=sess.uuid)
    assert (row.status, row.actor_id, row.expires_at is not None) == ("open", env.user.uuid, True)
    event = AuditEvent.objects.get(action="execution.session_opened")
    assert event.object_uuid == sess.uuid
    assert env.db_name not in repr(event.data)


def test_commands_share_one_connection_and_rollback_undoes_changes(ready, serve):
    env = ready()
    serve()
    sess = open_(env)

    run(env, sess, "BEGIN")
    run(env, sess, "INSERT INTO sink VALUES (1)")
    inside = run(env, sess, "SELECT count(*) FROM sink")
    outside = count(env)
    run(env, sess, "ROLLBACK")

    assert inside.result.rows == [[1]]
    assert outside == 0
    assert count(env) == 0
    assert ExecutionJob.objects.filter(session__uuid=sess.uuid).count() == 4


def test_close_rolls_the_open_transaction_back(ready, serve):
    env = ready()
    serve()
    sess = open_(env)
    run(env, sess, "BEGIN")
    run(env, sess, "INSERT INTO sink VALUES (1)")

    closed = commands.close_session(env.actor, sess.uuid)

    assert closed.status == "closed"
    assert SQLSession.objects.get(uuid=sess.uuid).status == "closed"
    assert count(env) == 0
    with pytest.raises(Conflict):
        run(env, sess, "SELECT 1")


def test_close_of_a_closed_session_is_repeatable(ready, serve):
    env = ready()
    serve()
    sess = open_(env)
    commands.close_session(env.actor, sess.uuid)

    assert commands.close_session(env.actor, sess.uuid).status == "closed"


def test_second_command_during_a_running_one_is_a_conflict(ready, serve, settings):
    env = ready()
    serve()
    settings.EXECUTION = {**settings.EXECUTION, "wait_ms": 100}
    sess = open_(env)
    first = run(env, sess, "SELECT pg_sleep(1.5)")
    assert first.status in ("accepted", "running")

    with pytest.raises(Conflict):
        run(env, sess, "SELECT 1")

    busy = ExecutionJob.objects.filter(status="infra_error").get()
    assert busy.result.error_code == "session_busy"
    end = time.monotonic() + 10
    while queries.get(env.actor, first.uuid).status != "succeeded" and time.monotonic() < end:
        time.sleep(0.1)
    assert run(env, sess, "SELECT 1").status == "succeeded"


def test_idle_session_expires_and_its_transaction_is_rolled_back(ready, serve):
    env = ready()
    serve(session_ttl=0.5)
    sess = open_(env)
    run(env, sess, "BEGIN")
    run(env, sess, "INSERT INTO sink VALUES (1)")

    time.sleep(1.5)

    with pytest.raises(Conflict):
        run(env, sess, "SELECT 1")
    assert SQLSession.objects.get(uuid=sess.uuid).status == "expired"
    assert count(env) == 0


def test_runner_not_knowing_the_session_marks_it_lost(ready, serve):
    env = ready()
    serve()
    sess = SQLSession.objects.create(actor_id=env.user.uuid, generation_id=_generation(env))

    with pytest.raises(Conflict):
        run(env, sess, "SELECT 1")

    assert SQLSession.objects.get(pk=sess.pk).status == "lost"


def test_session_of_another_generation_is_refused(ready, serve):
    env, other = ready(), ready()
    serve()
    sess = SQLSession.objects.create(actor_id=env.user.uuid, generation_id=_generation(other))

    with pytest.raises(VersionConflict):
        run(env, sess, "SELECT 1")


def test_foreign_unknown_and_guest_sessions_are_refused(ready, serve):
    env, other = ready(), ready()
    serve()
    sess = open_(env)

    with pytest.raises(NotFound):
        open_(env, who=other.actor)
    with pytest.raises(NotFound):
        open_(env, who=guest())
    for call in (
        lambda: commands.close_session(other.actor, sess.uuid),
        lambda: commands.close_session(env.actor, uuid4()),
        lambda: commands.close_session(guest(), sess.uuid),
        lambda: commands.run(other.actor, other.ref.uuid, 1, "SELECT 1", sess.uuid, "k"),
        lambda: commands.run(env.actor, env.ref.uuid, 1, "SELECT 1", uuid4(), "k"),
    ):
        with pytest.raises(NotFound):
            call()


def test_open_with_a_stale_generation_is_a_version_conflict(ready, serve):
    env = ready()
    serve()

    with pytest.raises(VersionConflict):
        open_(env, gen=2)
    assert SQLSession.objects.count() == 0


def test_unavailable_runner_leaves_a_lost_session(ready, settings):
    env = ready()
    settings.RUNNER_URL = "http://127.0.0.1:1"

    with pytest.raises(Unavailable):
        open_(env)

    assert SQLSession.objects.get().status == "lost"


def test_runner_session_limit_is_rate_limited(ready, serve):
    env = ready()
    serve(max_sessions=0)

    with pytest.raises(RateLimited):
        open_(env)

    assert SQLSession.objects.get().status == "lost"


def _generation(env):
    from modules.environments.models import EnvironmentGeneration

    return EnvironmentGeneration.objects.get(environment__uuid=env.ref.uuid, number=1).uuid


def test_a_changed_engine_version_refuses_a_session_instead_of_crashing(ready, serve, monkeypatch):
    env = ready()
    serve()
    sess = open_(env)
    monkeypatch.setitem(ENGINE_VERSIONS, POSTGRESQL, "19")

    with pytest.raises(Unavailable):
        commands.close_session(env.actor, sess.uuid)
    with pytest.raises(Unavailable):
        open_(env)

    # закрытие не подтверждено, поэтому прежняя сессия остаётся открытой до истечения срока
    assert SQLSession.objects.get(uuid=sess.uuid).status == "open"
    assert SQLSession.objects.exclude(uuid=sess.uuid).get().status == "lost"
