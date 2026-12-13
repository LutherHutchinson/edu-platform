import logging
import re

from django.db import connection, transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.operations import registry
from modules.operations.contracts import (
    DONE,
    FAILED,
    MAX_EVENT_ATTEMPTS,
    NOT_DONE,
    QUEUED,
    RUNNING,
    SUCCEEDED,
    UNDETERMINED,
    UNKNOWN,
)
from modules.operations.dispatch import dispatch
from modules.operations.exceptions import Conflict, IdempotencyMismatch, NotFound, ValidationError
from modules.operations.models import InboxMessage, Operation, OutboxMessage

log = logging.getLogger(__name__)
HASH = re.compile(r"[0-9a-f]{64}")


def begin(actor, kind, key, payload_hash):
    """Новая операция или уже существующая с тем же ключом и тем же хешем."""
    _check_input(kind, key, payload_hash)
    op, created = Operation.objects.get_or_create(
        actor_uuid=actor.user_uuid,
        kind=kind,
        idempotency_key=key,
        defaults={"payload_hash": payload_hash},
    )
    if op.payload_hash != payload_hash:
        raise IdempotencyMismatch("key is already used with another payload")
    if created:
        dispatch(op.uuid)
    return op.to_ref()


def start(actor, operation):
    """Забирает операцию в работу и возвращает номер попытки; вторая доставка получает conflict."""
    with transaction.atomic():
        done = Operation.objects.filter(uuid=operation, status=QUEUED).update(
            status=RUNNING, attempts=F("attempts") + 1, heartbeat_at=Now(), updated_at=Now()
        )
        if not done:
            raise _refusal(operation)
        # строка заблокирована нашим update, номер попытки уже наш
        return Operation.objects.values_list("attempts", flat=True).get(uuid=operation)


def heartbeat(actor, operation, attempt):
    _move(operation, attempt, RUNNING, heartbeat_at=Now())


def succeed(actor, operation, attempt, result_ref):
    _move(operation, attempt, RUNNING, status=SUCCEEDED, result_ref=result_ref)


def fail(actor, operation, attempt, code):
    _move(operation, attempt, RUNNING, status=FAILED, error_code=code)


def mark_unknown(actor, operation, attempt):
    _move(operation, attempt, RUNNING, status=UNKNOWN)


def register(kind, handler, reconcile, retry_safe=False):
    """Вид операции; модули вызывают при старте процесса, контекста пользователя здесь нет."""
    registry.register(kind, handler, reconcile, retry_safe)


def subscribe(event_type, consumer, handler):
    """Подписчик события; вызывается при старте процесса, как register."""
    registry.subscribe(event_type, consumer, handler)


def reconcile(actor, operation):
    """Сверка unknown-операции с внешним миром; эффект повторяется только для retry_safe видов."""
    op = Operation.objects.filter(uuid=operation).first()
    if op is None:
        raise NotFound("operation is not available")
    if op.status != UNKNOWN:
        raise Conflict("operation is not in the expected state")
    entry = registry.get(op.kind)
    if entry is None:
        raise NotFound("operation kind is not registered")
    outcome = entry.reconcile(op.to_ref())
    if outcome.state == DONE:
        _move(operation, op.attempts, UNKNOWN, status=SUCCEEDED, result_ref=outcome.result_ref)
    elif outcome.state == NOT_DONE and entry.retry_safe:
        _move(operation, op.attempts, UNKNOWN, status=QUEUED, heartbeat_at=None)
        dispatch(operation)
    elif outcome.state == NOT_DONE:
        _move(operation, op.attempts, UNKNOWN, status=FAILED, error_code="not_done")
    elif outcome.state != UNDETERMINED:
        raise ValueError(f"unknown reconcile state {outcome.state!r}")


def publish(actor, event):
    """Событие уходит в outbox той же транзакцией, что и изменение вызывающего; возвращает event_id."""
    _require_transaction()
    if not 0 < len(event.type) <= 100:
        raise ValidationError("event type is invalid")
    return OutboxMessage.objects.create(type=event.type, payload=event.payload).event_id


def once(actor, consumer, event_id):
    """True только первому потребителю события; отметка откатывается вместе с его транзакцией."""
    _require_transaction()
    _, created = InboxMessage.objects.get_or_create(consumer=consumer, event_id=event_id)
    return created


def stopped_events(actor):
    """События, исчерпавшие запуски потребителя: (event_id, type, created_at)."""
    return list(_stopped().order_by("id").values_list("event_id", "type", "created_at"))


def redeliver(actor, event_id):
    """Обнуляет запуски остановленного события, relay отправит его снова."""
    if not _stopped().filter(event_id=event_id).update(attempts=0, published_at=None):
        if OutboxMessage.objects.filter(event_id=event_id).exists():
            raise Conflict("event is not stopped")
        raise NotFound("event is not available")
    # уровень warning: info в этом проекте не пишется
    log.warning("event redelivery requested: event=%s correlation=%s", event_id, actor.correlation_id)


def _stopped():
    return OutboxMessage.objects.filter(delivered_at__isnull=True, attempts__gte=MAX_EVENT_ATTEMPTS)


def _require_transaction():
    if not connection.in_atomic_block:
        raise RuntimeError("must be called inside the caller's transaction")


def _move(operation, attempt, current, **fields):
    # условие в самом UPDATE: проигравший в гонке и опоздавшая попытка ничего не меняют
    done = Operation.objects.filter(uuid=operation, status=current, attempts=attempt).update(updated_at=Now(), **fields)
    if not done:
        raise _refusal(operation)


def _refusal(operation):
    if Operation.objects.filter(uuid=operation).exists():
        return Conflict("operation is not in the expected state")
    return NotFound("operation is not available")


def _check_input(kind, key, payload_hash):
    if not 0 < len(kind) <= 50 or not 0 < len(key) <= 100 or not HASH.fullmatch(payload_hash):
        raise ValidationError("kind, key or payload_hash is invalid")
