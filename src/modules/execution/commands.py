from django.conf import settings
from django.db import transaction

from modules.audit import commands as audit
from modules.audit.contracts import EXECUTION, ObjectRef
from modules.environments import queries as environments
from modules.execution import jobs
from modules.execution.contracts import FINAL
from modules.execution.exceptions import (
    Conflict,
    IdempotencyMismatch,
    RateLimited,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.execution.runner import RunnerUnavailable, client

KEY_LIMIT = 128


def run(actor, environment, expected_generation, sql, session, idempotency_key):
    """Запись запуска и аудит одной транзакцией до вызова runner; повторной отправки нет ни при каком исходе."""
    _check(sql, session, idempotency_key)
    target = environments.target(actor, environment, expected_generation)
    digest = jobs.payload_hash(environment, target.generation, session, sql)
    with transaction.atomic():
        job, created = jobs.create(actor, target.generation_uuid, sql, idempotency_key, digest)
        if created:
            audit.record(
                actor,
                "execution.run",
                ObjectRef(EXECUTION, job.uuid),
                "sql run",
                {"environment": str(environment), "generation": target.generation},
            )
    if not created:
        if job.payload_hash != digest:
            raise IdempotencyMismatch("idempotency key is bound to another request")
        return jobs.to_ref(job)
    _send(job, target, sql)
    return jobs.to_ref(job)


def cancel(actor, execution):
    job = jobs.own(actor, execution)
    if job.status not in FINAL:
        target = environments.generation_target(actor, job.generation_id)
        try:
            reply = client().cancel(str(job.uuid), target.db_name, target.generation)
        except RunnerUnavailable as err:
            raise Unavailable("runner is unavailable") from err
        if reply.status == 200:
            jobs.apply(job, reply.body)
        else:
            jobs.finish(job, "unknown")
    return jobs.to_ref(job)


def _send(job, target, sql):
    req = {
        "execution_id": str(job.uuid),
        "db_name": target.db_name,
        "generation": target.generation,
        "engine": target.engine,
        "engine_version": target.engine_version,
        "mode": "statement",
        "sql": sql,
        "limits": {k: settings.EXECUTION[k] for k in ("timeout_ms", "max_rows", "max_bytes")},
        "wait_ms": settings.EXECUTION["wait_ms"],
    }
    try:
        reply = client().execute(req)
    except RunnerUnavailable as err:
        # после отправки исход неизвестен, до отправки запрос не исполнялся
        if err.sent:
            return jobs.finish(job, "unknown")
        return jobs.finish(job, "infra_error", code="unavailable", message="runner is unavailable")
    if reply.status in (200, 202):
        return jobs.apply(job, reply.body)
    _refused(job, reply)


def _refused(job, reply):
    code = reply.body.get("error", f"runner_{reply.status}")
    jobs.finish(job, "infra_error", code=code, message="runner did not accept the request")
    if reply.status == 429:
        raise RateLimited("runner is busy")
    if code == "stale_generation":
        raise VersionConflict("generation is not current")
    if code in ("environment_blocked", "binding_conflict"):
        raise Conflict("environment is blocked")


def _check(sql, session, key):
    if not isinstance(sql, str) or not sql.strip():
        raise ValidationError("sql is required")
    if not isinstance(key, str) or not key.strip() or len(key) > KEY_LIMIT:
        raise ValidationError("idempotency key is required")
    if session is not None:
        raise ValidationError("sessions are not supported yet")
