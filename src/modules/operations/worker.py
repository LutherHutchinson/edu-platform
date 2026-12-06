import logging
from datetime import timedelta
from functools import partial
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.operations import commands, registry
from modules.operations.contracts import QUEUED, RUNNING, UNKNOWN
from modules.operations.dispatch import dispatch
from modules.operations.exceptions import Conflict, HandlerFailed, NotFound
from modules.operations.models import Operation
from shared.actor import ActorContext

log = logging.getLogger(__name__)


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
        commands.fail(who, operation, attempt, "unregistered")
        return
    try:
        result = entry.handler(ref, attempt, partial(commands.heartbeat, who, operation, attempt))
    except HandlerFailed as err:
        _finish(commands.fail, who, operation, attempt, err.code)
    except Exception:
        # исход неизвестен: эффект мог случиться, поэтому не failed и не повтор
        log.exception("operation handler failed: operation=%s kind=%s attempt=%s", operation, ref.kind, attempt)
        _finish(commands.mark_unknown, who, operation, attempt)
    else:
        _finish(commands.succeed, who, operation, attempt, result)


def sweep():
    """Подбирает зависшее: молчащие running, unknown на сверку, потерянные в очереди queued."""
    now = timezone.now()
    who = _system()
    silent = Operation.objects.filter(
        status=RUNNING, heartbeat_at__lt=now - timedelta(seconds=settings.OPERATIONS_STALE_AFTER)
    )
    for op in silent:
        _finish(commands.mark_unknown, who, op.uuid, op.attempts)
    for op in Operation.objects.filter(status=UNKNOWN):
        try:
            commands.reconcile(who, op.uuid)
        except Exception:
            log.exception("operation reconcile failed: operation=%s kind=%s", op.uuid, op.kind)
    lost = Operation.objects.filter(
        status=QUEUED, updated_at__lt=now - timedelta(seconds=settings.OPERATIONS_REDELIVER_AFTER)
    )
    for op in lost:
        dispatch(op.uuid)


def deliver(event_id, event_type, payload):
    """Потребитель срабатывает один раз на событие: отметка inbox и эффект в одной транзакции."""
    for consumer, handler in registry.subscribers(event_type):
        with transaction.atomic():
            if commands.once(_system(), consumer, event_id):
                handler(event_id, payload)


def _finish(command, who, operation, attempt, *args):
    try:
        command(who, operation, attempt, *args)
    except Conflict:
        # состояние уже сменили (sweeper или сверка); эффект разберёт reconcile
        log.warning("operation state changed under the worker: operation=%s attempt=%s", operation, attempt)


def _system():
    return ActorContext(user_uuid=None, correlation_id=uuid4())
