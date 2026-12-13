import logging
from uuid import UUID

from celery import shared_task
from django.conf import settings
from redis import Redis

from modules.operations import commands, worker
from modules.operations.contracts import EVENT_ROUND, MAX_CRASHES, MAX_EVENT_ATTEMPTS
from modules.operations.relay import relay_outbox

log = logging.getLogger(__name__)
CRASH_WINDOW = 3600
_store = Redis.from_url(settings.CELERY_BROKER_URL)


@shared_task(name="operations.execute")
def execute_operation(operation):
    worker.execute(UUID(operation))


@shared_task(name="operations.sweep")
def sweep_operations():
    worker.sweep()


@shared_task(name="operations.relay")
def relay_events():
    relay_outbox(_send)


# сбой потребителя повторяется: сообщение в outbox уже отмечено опубликованным
@shared_task(
    name="operations.deliver_event", autoretry_for=(Exception,), retry_backoff=True, max_retries=EVENT_ROUND - 1
)
def deliver_event(event_id, event_type, payload):
    key = _crash_key(event_id)
    # отметка снимается в finally, при гибели процесса она остаётся и копится
    with _store.pipeline() as pipe:
        crashes, _ = pipe.incr(key).expire(key, CRASH_WINDOW, nx=True).execute()
    if crashes > MAX_CRASHES:
        log.error("event delivery stopped: event=%s type=%s crashes=%s", event_id, event_type, MAX_CRASHES)
        return
    attempt = None
    try:
        attempt = worker.claim(UUID(event_id))
        if attempt is None:
            # после гибели процесса на последнем запуске это единственный след остановки
            _log_stopped(event_id, event_type)
            return
        worker.deliver(UUID(event_id), event_type, payload)
    except Exception as err:
        # Celery пишет текст исключения при повторе и после исчерпания попыток, поэтому в лог идёт только класс
        log.warning("event delivery failed: event=%s type=%s error=%s", event_id, event_type, type(err).__name__)
        if attempt == MAX_EVENT_ATTEMPTS:
            _log_stopped(event_id, event_type)
        raise RuntimeError("event delivery failed") from None
    finally:
        _store.delete(key)


def redeliver(actor, event_id):
    """Возвращает остановленное событие в очередь и забывает его гибели процесса."""
    # Redis первым: если он недоступен, счётчик в базе не тронут и команду можно повторить
    _store.delete(_crash_key(event_id))
    commands.redeliver(actor, event_id)


def _log_stopped(event_id, event_type):
    log.error("event delivery stopped: event=%s type=%s attempts=%s", event_id, event_type, MAX_EVENT_ATTEMPTS)


def _crash_key(event_id):
    return f"operations:crashes:{event_id}"


def _send(row):
    deliver_event.delay(str(row.event_id), row.type, row.payload)
