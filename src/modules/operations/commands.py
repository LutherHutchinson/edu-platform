import re

from django.db import connection, transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.operations.contracts import FAILED, QUEUED, RUNNING, SUCCEEDED, UNKNOWN
from modules.operations.exceptions import Conflict, IdempotencyMismatch, NotFound, ValidationError
from modules.operations.models import InboxMessage, Operation, OutboxMessage

HASH = re.compile(r"[0-9a-f]{64}")


def begin(actor, kind, key, payload_hash):
    """Новая операция или уже существующая с тем же ключом и тем же хешем."""
    _check_input(kind, key, payload_hash)
    op, _ = Operation.objects.get_or_create(
        actor_uuid=actor.user_uuid,
        kind=kind,
        idempotency_key=key,
        defaults={"payload_hash": payload_hash},
    )
    if op.payload_hash != payload_hash:
        raise IdempotencyMismatch("key is already used with another payload")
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
