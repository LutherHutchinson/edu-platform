from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.execution.contracts import JOB_STATUSES, PURPOSES, SESSION_STATUSES


def _in(field, values):
    return models.Q(**{f"{field}__in": values})


def _actor():
    return models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="actor_uuid", on_delete=models.PROTECT, related_name="+"
    )


def _generation():
    return models.ForeignKey(
        "environments.EnvironmentGeneration",
        to_field="uuid",
        db_column="generation_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )


class SQLSession(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    generation = _generation()
    actor = _actor()
    status = models.CharField(max_length=16, default="open")
    expires_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=_in("status", SESSION_STATUSES), name="sqlsession_status_known")
        ]


class ExecutionJob(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    generation = _generation()
    actor = _actor()
    session = models.ForeignKey(SQLSession, null=True, on_delete=models.PROTECT, related_name="+")
    purpose = models.CharField(max_length=16, default="interactive")
    # текст запроса студента: в аудит и логи не попадает
    sql = models.TextField()
    idempotency_key = models.CharField(max_length=128)
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default="accepted")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["actor", "idempotency_key"], name="job_key_unique"),
            models.CheckConstraint(condition=_in("status", JOB_STATUSES), name="job_status_known"),
            models.CheckConstraint(condition=_in("purpose", PURPOSES), name="job_purpose_known"),
        ]


class ExecutionAttempt(models.Model):
    job = models.ForeignKey(ExecutionJob, on_delete=models.PROTECT, related_name="attempts")
    number = models.PositiveIntegerField()
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["job", "number"], name="attempt_number_unique")]


class ExecutionResult(models.Model):
    job = models.OneToOneField(ExecutionJob, on_delete=models.PROTECT, related_name="result")
    columns = models.JSONField()
    row_count = models.PositiveIntegerField()
    truncated = models.BooleanField()
    preview = models.JSONField()
    error_code = models.CharField(max_length=32, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
