from uuid import UUID

from celery import shared_task

from modules.operations import worker
from modules.operations.relay import relay_outbox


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
@shared_task(name="operations.deliver_event", autoretry_for=(Exception,), retry_backoff=True, max_retries=5)
def deliver_event(event_id, event_type, payload):
    try:
        worker.deliver(UUID(event_id), event_type, payload)
    except Exception:
        # Celery пишет текст исключения при повторе и после исчерпания попыток
        raise RuntimeError("event delivery failed") from None


def _send(row):
    deliver_event.delay(str(row.event_id), row.type, row.payload)
