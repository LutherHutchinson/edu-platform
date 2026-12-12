import os
import signal
from time import sleep
from uuid import uuid4

import pytest
from django.conf import settings
from django.db import transaction
from people import actor
from redis import Redis
from worker_support import prefork_worker, wait_until

from config.celery import app
from modules.operations import commands, registry
from modules.operations.contracts import MAX_CRASHES, Event
from modules.operations.models import OutboxMessage
from modules.operations.tasks import deliver_event, relay_events

pytestmark = pytest.mark.usefixtures("committed")


@pytest.fixture
def store():
    return Redis.from_url(settings.CELERY_BROKER_URL)


@pytest.fixture(autouse=True)
def clean_queue(store):
    app.control.purge()
    # purge не трогает unacked, а там остаются сообщения убитых воркеров из соседних тестов
    store.delete("unacked", "unacked_index")
    yield
    app.control.purge()


def publish(consumer):
    name = f"evt.{uuid4().hex[:8]}"
    registry.subscribe(name, "grader", consumer)
    with transaction.atomic():
        event_id = commands.publish(actor(), Event(name, {}))
    return name, event_id


# WORK-FR-019
def test_event_that_kills_the_child_is_not_requeued_forever(store, django_db_blocker):
    calls = f"crash.{uuid4().hex}"

    def poison(event_id, payload):
        store.incr(calls)
        store.expire(calls, 300)
        os.kill(os.getpid(), signal.SIGKILL)

    _, event_id = publish(poison)

    with prefork_worker(django_db_blocker) as main:
        relay_events()
        wait_until(lambda: int(store.get(calls) or 0) >= MAX_CRASHES, timeout=60)
        # возврат в очередь занимает до нескольких секунд
        wait_until(lambda: (store.llen("celery"), store.hlen("unacked")) == (0, 0), timeout=30)
        sleep(6)
        assert main.is_alive()
        assert (store.llen("celery"), store.hlen("unacked")) == (0, 0)

    assert int(store.get(calls)) == MAX_CRASHES
    assert OutboxMessage.objects.get(event_id=event_id).delivered_at is None


# WORK-FR-019
def test_ordinary_failures_are_not_counted_as_crashes(store):
    calls = []

    def broken(event_id, payload):
        calls.append(event_id)
        raise ValueError

    name, event_id = publish(broken)

    for _ in range(MAX_CRASHES + 2):
        with pytest.raises(RuntimeError, match="event delivery failed"):
            deliver_event.run(str(event_id), name, {})

    assert len(calls) == MAX_CRASHES + 2


# WORK-FR-019
def test_event_over_the_crash_limit_is_skipped(store):
    calls = []
    name, event_id = publish(lambda event_id, payload: calls.append(event_id))
    key = f"operations:crashes:{event_id}"
    store.set(key, MAX_CRASHES, ex=60)

    deliver_event.run(str(event_id), name, {})
    assert calls == []

    store.delete(key)
    deliver_event.run(str(event_id), name, {})
    assert calls == [event_id]
    assert not store.exists(key)
