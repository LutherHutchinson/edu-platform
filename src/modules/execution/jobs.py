import hashlib
import json

from django.db import IntegrityError, transaction
from django.db.models.functions import Now

from modules.execution.contracts import FINAL, OPEN_STATUSES, SUCCEEDED, ExecutionRef, ResultRef
from modules.execution.exceptions import NotFound
from modules.execution.models import ExecutionAttempt, ExecutionJob, ExecutionResult

RUNNER_STATUSES = {"running", "succeeded", "sql_error", "infra_error", "cancelled", "unknown"}


def payload_hash(environment, generation, session, sql):
    raw = json.dumps([str(environment), generation, str(session) if session else None, sql])
    return hashlib.sha256(raw.encode()).hexdigest()


def create(actor, generation_uuid, sql, key, digest, session=None):
    """Запись запуска и его единственная попытка; возвращает (запись, создана ли она этим вызовом)."""
    try:
        with transaction.atomic():
            job = ExecutionJob.objects.create(
                actor_id=actor.user_uuid,
                generation_id=generation_uuid,
                session=session,
                sql=sql,
                idempotency_key=key,
                payload_hash=digest,
            )
            ExecutionAttempt.objects.create(job=job, number=1, started_at=Now())
            return job, True
    except IntegrityError:
        return ExecutionJob.objects.get(actor_id=actor.user_uuid, idempotency_key=key), False


def finish(job, status, body=None, code="", message=""):
    """Условное обновление: исход, уже записанный параллельным вызовом, не перезаписывается."""
    with transaction.atomic():
        moved = ExecutionJob.objects.filter(pk=job.pk, status__in=OPEN_STATUSES).update(status=status, updated_at=Now())
        if not moved:
            return
        if status in FINAL:
            ExecutionAttempt.objects.filter(job=job, number=1).update(finished_at=Now())
            ExecutionResult.objects.create(job=job, **_result(status, body, code, message))


def apply(job, body):
    """Переносит ответ runner в запись; неожиданный статус считается неизвестным исходом."""
    status = body.get("status")
    if status not in RUNNER_STATUSES:
        return finish(job, "unknown")
    error = body.get("error") or {}
    finish(job, status, body, error.get("code", ""), error.get("message", ""))


def _result(status, body, code, message):
    body = body or {}
    ok = status == SUCCEEDED
    return {
        "columns": body.get("columns", []) if ok else [],
        "row_count": body.get("row_count", 0) if ok else 0,
        "truncated": body.get("truncated", False) if ok else False,
        "preview": body.get("rows", []) if ok else [],
        "error_code": code,
        "error_message": message,
    }


def to_ref(job):
    job.refresh_from_db()
    result = ExecutionResult.objects.filter(job=job).first() if job.status in FINAL else None
    if result is None:
        return ExecutionRef(job.uuid, job.status, None)
    dto = ResultRef(
        result.columns, result.preview, result.row_count, result.truncated, result.error_code, result.error_message
    )
    return ExecutionRef(job.uuid, job.status, dto)


def own(actor, execution):
    """Запуск автора; чужой и неизвестный дают один отказ."""
    job = ExecutionJob.objects.filter(uuid=execution, actor_id=actor.user_uuid).first()
    if job is None:
        raise NotFound("execution is not available")
    return job
