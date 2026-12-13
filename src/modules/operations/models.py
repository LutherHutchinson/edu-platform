from uuid import uuid4

from django.db import models

from modules.operations.contracts import STATUSES, OperationRef


class Operation(models.Model):
    """Состояние фоновой операции; в строке нет содержимого, только хеш для сверки повторов."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    kind = models.CharField(max_length=50)
    actor_uuid = models.UUIDField(null=True)
    idempotency_key = models.CharField(max_length=100)
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default="queued")
    attempts = models.PositiveIntegerField(default=0)
    heartbeat_at = models.DateTimeField(null=True)
    result_ref = models.CharField(max_length=200, blank=True)
    error_code = models.CharField(max_length=50, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["actor_uuid", "kind", "idempotency_key"], nulls_distinct=False, name="operation_key_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=STATUSES),
                name="operation_status_known",
            ),
        ]

    def to_ref(self):
        return OperationRef(
            self.uuid, self.kind, self.idempotency_key, self.status, self.attempts, self.result_ref, self.error_code
        )


class OutboxMessage(models.Model):
    """Событие пишется в транзакции изменения; relay отправляет его после фиксации."""

    created_at = models.DateTimeField(auto_now_add=True)
    event_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    type = models.CharField(max_length=100)
    payload = models.JSONField()
    published_at = models.DateTimeField(null=True)
    # ставит потребитель после работы всех подписчиков; без неё sweeper отправит событие снова
    delivered_at = models.DateTimeField(null=True)
    # запуски потребителя, а не отправки relay: пока воркер лежит, счётчик не растёт
    attempts = models.PositiveIntegerField(db_default=0)


class InboxMessage(models.Model):
    consumer = models.CharField(max_length=100)
    event_id = models.UUIDField()
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["consumer", "event_id"], name="inbox_consumer_event_unique")]
