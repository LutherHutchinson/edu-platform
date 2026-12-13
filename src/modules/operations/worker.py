import logging
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from threading import Event, Thread
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.models.functions import Now
from django.utils import timezone

from modules.operations import commands, registry
from modules.operations.contracts import EVENT_ROUND, MAX_EVENT_ATTEMPTS, QUEUED, RUNNING, UNKNOWN
from modules.operations.dispatch import dispatch
from modules.operations.exceptions import Conflict, HandlerFailed, NotFound
from modules.operations.models import Operation, OutboxMessage
from shared.actor import ActorContext
from shared.errors import AppError

log = logging.getLogger(__name__)

RESULT_REF_MAX = 200
# предел паузы между повторами ждущей операции, в порогах OPERATIONS_REDELIVER_AFTER
REDELIVER_BACKOFF_MAX = 8


def execute(operation):
    """Тело задачи Celery: повторная доставка и чужая попытка получают conflict и ничего не делают."""
    who = _system()
    try:
        attempt = commands.start(who, operation)
    except (Conflict, NotFound):
        return
    ref = Operation.objects.get(uuid=operation).to_ref()
    entry = registry.get(ref.kind)
    if entry is None:
        # воркер без нужного модуля: сбой окружения, не отказ; сверка подберёт операцию, когда вид появится
        log.error("operation kind is not registered: operation=%s kind=%s", operation, ref.kind)
        _finish(commands.mark_unknown, who, operation, attempt)
        return
    try:
        with _beating(who, operation, attempt):
            result = entry.handler(ref, attempt, partial(commands.heartbeat, who, operation, attempt))
        if not isinstance(result, str) or len(result) > RESULT_REF_MAX:
            raise TypeError("handler result must be a string up to 200 characters")
    except HandlerFailed as err:
        _finish(commands.fail, who, operation, attempt, err.code)
    except Exception as err:
        # исход неизвестен: эффект мог случиться, поэтому не failed и не повтор
        # текст ошибки не пишем, в нём бывают данные
        log.error(
            "operation handler failed: operation=%s kind=%s attempt=%s error=%s",
            operation,
            ref.kind,
            attempt,
            type(err).__name__,
        )
        _finish(commands.mark_unknown, who, operation, attempt)
    else:
        _finish(commands.succeed, who, operation, attempt, result)


def sweep():
    """Подбирает зависшее: молчащие running, unknown на сверку, потерянные queued и события без доставки."""
    now = timezone.now()
    who = _system()
    before = now - timedelta(seconds=settings.OPERATIONS_STALE_AFTER)
    for op in Operation.objects.filter(status=RUNNING, heartbeat_at__lt=before):
        expire(op.uuid, op.attempts, before)
    for op in Operation.objects.filter(status=UNKNOWN):
        try:
            commands.reconcile(who, op.uuid)
        except Exception as err:
            log.error("operation reconcile failed: operation=%s kind=%s error=%s", op.uuid, op.kind, type(err).__name__)
    _redeliver_queued(now)
    _republish_events(now)


def _redeliver_queued(now):
    base = timedelta(seconds=settings.OPERATIONS_REDELIVER_AFTER)
    for op in Operation.objects.filter(status=QUEUED, updated_at__lt=now - base):
        # ни разу не взятую шлём всё реже: при длинной очереди копии копились бы каждый порог
        if not op.attempts and now - op.updated_at < min(op.updated_at - op.created_at, base * REDELIVER_BACKOFF_MAX):
            continue
        # метка обновляется, чтобы следующий sweep не слал ту же доставку снова
        Operation.objects.filter(uuid=op.uuid, status=QUEUED).update(updated_at=Now())
        dispatch(op.uuid)


def _republish_events(now):
    """Пауза удваивается с каждым кругом, чтобы сбой зависимости не исчерпал предел за минуты."""
    base = settings.OPERATIONS_EVENT_REDELIVER_AFTER
    for n in range(MAX_EVENT_ATTEMPTS // EVENT_ROUND):
        first = n * EVENT_ROUND + 1 if n else 0
        last = min((n + 1) * EVENT_ROUND, MAX_EVENT_ATTEMPTS - 1)
        OutboxMessage.objects.filter(
            delivered_at__isnull=True,
            published_at__lt=now - timedelta(seconds=base * 2 ** min(n, 3)),
            attempts__range=(first, last),
        ).update(published_at=None)


def expire(operation, attempt, before):
    """running -> unknown, только если пульса так и не было после порога: воркер мог ожить после выборки."""
    done = Operation.objects.filter(uuid=operation, status=RUNNING, attempts=attempt, heartbeat_at__lt=before).update(
        status=UNKNOWN, updated_at=Now()
    )
    return bool(done)


def claim(event_id):
    """Учитывает запуск потребителя и возвращает его номер; None, если предел исчерпан."""
    with transaction.atomic():
        rows = OutboxMessage.objects.select_for_update().filter(event_id=event_id)
        done = rows.values_list("attempts", flat=True).first()
        if done is None:
            return 0
        if done >= MAX_EVENT_ATTEMPTS:
            return None
        rows.update(attempts=done + 1)
    return done + 1


def deliver(event_id, event_type, payload):
    """Потребитель срабатывает один раз на событие: отметка inbox и эффект в одной транзакции."""
    for consumer, handler in registry.subscribers(event_type):
        with transaction.atomic():
            if commands.once(_system(), consumer, event_id):
                handler(event_id, payload)
    OutboxMessage.objects.filter(event_id=event_id).update(delivered_at=Now())


@contextmanager
def _beating(who, operation, attempt):
    """Пульс идёт, пока работает обработчик: долгая операция не должна выглядеть зависшей."""
    stop = Event()

    def loop():
        try:
            while not stop.wait(settings.OPERATIONS_HEARTBEAT_EVERY):
                try:
                    commands.heartbeat(who, operation, attempt)
                except AppError:
                    return
                except (DatabaseError, InterfaceError) as err:
                    log.warning("heartbeat skipped: operation=%s error=%s", operation, type(err).__name__)
                finally:
                    # между тактами соединение не нужно, в пуле оно нужнее обработчикам
                    connection.close()
        finally:
            connection.close()

    thread = Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def _finish(command, who, operation, attempt, *args):
    try:
        command(who, operation, attempt, *args)
    except Conflict:
        # состояние уже сменили (sweeper или сверка); эффект разберёт reconcile
        log.warning("operation state changed under the worker: operation=%s attempt=%s", operation, attempt)


def _system():
    return ActorContext(user_uuid=None, correlation_id=uuid4())
