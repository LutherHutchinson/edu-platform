from django.conf import settings
from django.db import transaction

from modules.audit import commands as audit
from modules.audit.contracts import EXECUTION, SQL_SESSION, ObjectRef
from modules.environments import queries as environments
from modules.environments.contracts import CHECK, POSTGRESQL
from modules.execution import jobs, sessions
from modules.execution.contracts import ASSESSMENT, EXPIRED, FINAL, LOST, OPEN, input_error
from modules.execution.exceptions import (
    Conflict,
    IdempotencyMismatch,
    NotFound,
    RateLimited,
    SessionGone,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.execution.models import ExecutionJob, SQLSession
from modules.execution.routing import EngineRefused
from modules.execution.runner import RunnerUnavailable, client

# коды, после которых runner точно не начинал исполнение
REFUSALS = (400, 401, 403, 404, 409, 413, 429)
SESSION_LOSS = {"session_expired": EXPIRED, "session_unavailable": LOST, "not_found": LOST}


def run(actor, environment, expected_generation, sql, session, idempotency_key):
    """Запись запуска и аудит одной транзакцией до вызова runner; повторной отправки нет ни при каком исходе."""
    session = _check(sql, session, idempotency_key)
    purpose = jobs.purpose_of(actor)
    if purpose == ASSESSMENT:
        _require_check_copy(actor, environment, session)
    digest = jobs.payload_hash(environment, expected_generation, session, sql)
    known = ExecutionJob.objects.filter(actor_id=actor.user_uuid, idempotency_key=idempotency_key).first()
    if known:
        return _replay(known, digest, purpose)
    target = environments.target(actor, environment, expected_generation)
    sess = _open_session_of(actor, session, target) if session else None
    with transaction.atomic():
        job, created = jobs.create(actor, target.generation_uuid, sql, idempotency_key, digest, sess)
        if created:
            audit.record(
                actor,
                "execution.run",
                ObjectRef(EXECUTION, job.uuid),
                "sql run",
                {"environment": str(environment), "generation": target.generation},
            )
    if not created:
        return _replay(job, digest, purpose)
    _send(job, target, sql, sess)
    return jobs.to_ref(job)


def _require_check_copy(actor, environment, session):
    if session is not None:
        raise ValidationError("sessions are not available for assessment runs")
    if environments.get(actor, environment).kind != CHECK:
        raise NotFound("environment is not available")


def _replay(job, digest, purpose):
    """Тот же ключ возвращает прежний запуск без проверки текущего состояния среды и сессии."""
    if job.payload_hash != digest or job.purpose != purpose:
        raise IdempotencyMismatch("idempotency key is bound to another request")
    return jobs.to_ref(job)


def cancel(actor, execution):
    job = jobs.own(actor, execution)
    if job.status not in FINAL:
        target = environments.generation_target(actor, job.generation_id)
        try:
            reply = _runner(target).cancel(str(job.uuid), target.db_name, target.generation)
        except EngineRefused:
            # пара вышла из таблицы после запуска (смена версии): исход нельзя подтвердить
            return jobs.to_ref(jobs.finish(job, "unknown"))
        except RunnerUnavailable as err:
            raise Unavailable("runner is unavailable") from err
        if reply.status == 200:
            jobs.apply(job, reply.body)
        else:
            jobs.finish(job, "unknown")
    return jobs.to_ref(job)


def _runner(target):
    return client(target.kind, target.engine, target.engine_version)


def _send(job, target, sql, sess):
    req = {
        "execution_id": str(job.uuid),
        "db_name": target.db_name,
        "generation": target.generation,
        "engine": target.engine,
        "engine_version": target.engine_version,
        "mode": "session" if sess else "statement",
        "sql": sql,
        "limits": _limits(target),
        "wait_ms": settings.EXECUTION["wait_ms"],
    }
    if sess:
        req["session_id"] = str(sess.uuid)
    try:
        reply = _runner(target).execute(req)
    except EngineRefused:
        # пара не из таблицы: runner не вызывался, запуск остаётся записанным
        return jobs.finish(job, "infra_error", code="engine_not_allowed", message="engine is not allowed")
    except RunnerUnavailable as err:
        # после отправки исход неизвестен, до отправки запрос не исполнялся
        if err.sent:
            return jobs.finish(job, "unknown")
        return jobs.finish(job, "infra_error", code="unavailable", message="runner is unavailable")
    if reply.status in (200, 202):
        if sess:
            sessions.touch(sess)
        return jobs.apply(job, reply.body)
    _refused(job, reply, sess)


def _limits(target):
    limits = {k: settings.EXECUTION[k] for k in ("timeout_ms", "max_rows", "max_bytes")}
    if target.kind != CHECK:
        limits["max_db_bytes"] = settings.LEARNING_DB_QUOTA
    return limits


def _refused(job, reply, sess):
    if reply.status not in REFUSALS:
        # прокси или сбой runner после доставки: SQL мог исполниться
        return jobs.finish(job, "unknown")
    code = str(reply.body.get("error", f"runner_{reply.status}"))[: jobs.CODE_LIMIT]
    jobs.finish(job, "infra_error", code=code, message="runner did not accept the request")
    if reply.status == 429:
        raise RateLimited("runner is busy")
    if code == "stale_generation":
        raise VersionConflict("generation is not current")
    if code in ("environment_blocked", "binding_conflict", "session_busy"):
        raise Conflict("environment or session is busy")
    if sess and code in SESSION_LOSS:
        sessions.set_status(sess, SESSION_LOSS[code])
        raise SessionGone("session is not available")


def _check(sql, session, key):
    if error := input_error(sql, key):
        raise ValidationError(error)
    return None if session is None else jobs.as_uuid(session)


def open_session(actor, environment, expected_generation):
    target = environments.target(actor, environment, expected_generation)
    if target.engine != POSTGRESQL:
        raise ValidationError("sessions are not available for this engine")
    with transaction.atomic():
        sess = SQLSession.objects.create(
            actor_id=actor.user_uuid, generation_id=target.generation_uuid, expires_at=sessions.expiry()
        )
        audit.record(
            actor,
            "execution.session_opened",
            ObjectRef(SQL_SESSION, sess.uuid),
            "session opened",
            {"environment": str(environment), "generation": target.generation},
        )
    try:
        reply = _runner(target).open_session(str(sess.uuid), target.db_name, target.generation)
    except (RunnerUnavailable, EngineRefused) as err:
        sessions.set_status(sess, LOST)
        raise Unavailable("runner is unavailable") from err
    if reply.status not in (200, 201):
        sessions.set_status(sess, LOST)
        _open_refused(reply)
    return sessions.ref(sess)


def close_session(actor, session):
    """Откат открытой транзакции делает runner; повторное закрытие возвращает итоговый статус."""
    sess = sessions.own(actor, session)
    if sess.status == OPEN:
        target = environments.generation_target(actor, sess.generation_id)
        try:
            reply = _runner(target).close_session(str(sess.uuid), target.db_name, target.generation)
        except (RunnerUnavailable, EngineRefused) as err:
            raise Unavailable("runner is unavailable") from err
        if reply.status == 409:
            raise Conflict("session is busy")
        sessions.set_status(sess, sessions.final(reply.body.get("status")) if reply.status == 200 else LOST)
    return sessions.ref(sess)


def _open_refused(reply):
    code = reply.body.get("error")
    if reply.status == 429:
        raise RateLimited("runner is busy")
    if code == "stale_generation":
        raise VersionConflict("generation is not current")
    if reply.status == 409:
        raise Conflict("session is not available")
    raise Unavailable("runner is unavailable")


def _open_session_of(actor, session, target):
    sess = sessions.own(actor, session)
    if sess.status != OPEN:
        raise SessionGone("session is not open")
    if sess.generation_id != target.generation_uuid:
        raise VersionConflict("session belongs to another generation")
    return sess
