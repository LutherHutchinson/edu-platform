"""G1-08 на настоящих PostgreSQL, Redis и Celery-воркере: eager-режим не используется."""

import logging
from contextlib import contextmanager
from datetime import timedelta
from time import monotonic, sleep
from uuid import uuid4

import pytest
from celery.contrib.testing.worker import start_worker
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from people import actor
from redis import Redis

from config.celery import app
from modules.operations import commands, registry, worker
from modules.operations.contracts import DONE, NOT_DONE, Event, Outcome
from modules.operations.models import InboxMessage, OutboxMessage
from modules.operations.tasks import deliver_event, execute_operation, relay_events

pytestmark = pytest.mark.usefixtures("committed")

WHO = actor()
HASH = "a" * 64
EFFECTS = []


@pytest.fixture(autouse=True)
def clean_queue():
    EFFECTS.clear()
    app.control.purge()
    yield
    app.control.purge()


def queue_length():
    return Redis.from_url(settings.CELERY_BROKER_URL).llen("celery")


@contextmanager
def running_worker(loglevel="WARNING"):
    with start_worker(app, perform_ping_check=False, loglevel=loglevel):
        yield


def register_kind(*, effect_then=None, retry_safe=False):
    """Вид с предметным эффектом, который виден в EFFECTS; после эффекта может «упасть»."""
    name = f"real.{uuid4().hex[:10]}"

    def handler(op, attempt, beat):
        EFFECTS.append(op.uuid)
        if effect_then:
            raise effect_then
        return "done"

    def reconcile(op):
        return Outcome(DONE, "found") if op.uuid in EFFECTS else Outcome(NOT_DONE)

    registry.register(name, handler, reconcile, retry_safe)
    return name


def wait_for(op_uuid, status, timeout=15):
    from modules.operations.models import Operation

    end = monotonic() + timeout
    while monotonic() < end:
        if Operation.objects.get(uuid=op_uuid).status == status:
            return
        sleep(0.1)
    raise AssertionError(f"{op_uuid} is {Operation.objects.get(uuid=op_uuid).status}, wanted {status}")


# F-OPS-01
def test_operation_is_delivered_after_begin_and_executed():
    name = register_kind()

    with running_worker():
        op = commands.begin(WHO, name, "k", HASH)
        wait_for(op.uuid, "succeeded")

    assert EFFECTS == [op.uuid]


# F-OPS-17
def test_one_delivery_taken_three_times_gives_one_effect():
    name = register_kind()

    with running_worker():
        op = commands.begin(WHO, name, "k", HASH)
        execute_operation.delay(str(op.uuid))
        execute_operation.delay(str(op.uuid))
        wait_for(op.uuid, "succeeded")
        sleep(1)

    assert EFFECTS == [op.uuid]


# F-OPS-16
def test_queue_wiped_after_begin_is_restored_from_postgres():
    from modules.operations.models import Operation

    name = register_kind()
    op = commands.begin(WHO, name, "k", HASH)
    app.control.purge()
    assert queue_length() == 0
    Operation.objects.update(updated_at=timezone.now() - timedelta(seconds=300))

    with running_worker():
        worker.sweep()
        wait_for(op.uuid, "succeeded")

    assert EFFECTS == [op.uuid]


# F-OPS-18
def test_crash_after_the_effect_is_reconciled_not_repeated():
    name = register_kind(effect_then=RuntimeError("worker lost the result"))

    with running_worker():
        op = commands.begin(WHO, name, "k", HASH)
        wait_for(op.uuid, "unknown")
        worker.sweep()
        wait_for(op.uuid, "succeeded")
        sleep(1)

    assert EFFECTS == [op.uuid]


# F-OPS-13, AC-010-13
def test_event_delivered_twice_runs_the_consumer_once():
    seen = []
    kind_of_event = f"evt.{uuid4().hex[:8]}"
    registry.subscribe(kind_of_event, "grader", lambda event_id, payload: seen.append(event_id))
    with transaction.atomic():
        event_id = commands.publish(WHO, Event(kind_of_event, {"n": 1}))

    with running_worker():
        relay_events.delay()
        deadline = monotonic() + 15
        while not seen and monotonic() < deadline:
            sleep(0.1)
        # сбой после отправки, до отметки: сообщение уйдёт снова с тем же event_id
        OutboxMessage.objects.update(published_at=None)
        relay_events.delay()
        sleep(1.5)

    assert seen == [event_id]
    assert OutboxMessage.objects.get(event_id=event_id).published_at is not None


# F-OPS-16 для событий
def test_event_lost_with_the_queue_is_republished_from_postgres():
    seen = []
    name = f"evt.{uuid4().hex[:8]}"
    registry.subscribe(name, "grader", lambda event_id, payload: seen.append(event_id))
    with transaction.atomic():
        event_id = commands.publish(WHO, Event(name, {"n": 1}))
    relay_events()
    app.control.purge()
    assert queue_length() == 0
    OutboxMessage.objects.update(published_at=timezone.now() - timedelta(seconds=600))

    with running_worker():
        worker.sweep()
        relay_events()
        deadline = monotonic() + 15
        while not seen and monotonic() < deadline:
            sleep(0.1)
        sleep(0.5)

    assert seen == [event_id]
    assert OutboxMessage.objects.get(event_id=event_id).delivered_at is not None


# F-OPS-19
@pytest.mark.parametrize("exhausted", [False, True], ids=["retry", "exhausted"])
def test_subscriber_errors_are_retried_without_logging_the_exception(exhausted, caplog):
    name = f"evt.{uuid4().hex[:8]}"
    marker = f"synthetic-{uuid4().hex}"
    received = []

    def consumer(event_id, payload):
        received.append(event_id)
        if exhausted or len(received) == 1:
            raise RuntimeError(marker)

    registry.subscribe(name, "grader", consumer)
    with transaction.atomic():
        event_id = commands.publish(WHO, Event(name, {}))

    trace = logging.getLogger("celery.app.trace")
    with running_worker("INFO"), caplog.at_level(logging.INFO, logger=trace.name):
        trace.addHandler(caplog.handler)
        try:
            job = deliver_event.apply_async(args=(str(event_id), name, {}), retries=5 if exhausted else 0)
            end = monotonic() + 15
            while monotonic() < end:
                if exhausted:
                    done = any(str(job.id) in msg and "raised unexpected" in msg for msg in caplog.messages)
                else:
                    done = OutboxMessage.objects.filter(event_id=event_id, delivered_at__isnull=False).exists()
                if done:
                    break
                sleep(0.05)
            else:
                pytest.fail("deliver_event did not finish")
        finally:
            trace.removeHandler(caplog.handler)

    messages = [message for message in caplog.messages if str(job.id) in message]
    assert any("retry:" in message for message in messages) is not exhausted
    assert received == [event_id] * (1 if exhausted else 2)
    assert InboxMessage.objects.filter(event_id=event_id, consumer="grader").exists() is not exhausted
    assert (OutboxMessage.objects.get(event_id=event_id).delivered_at is None) is exhausted
    assert marker not in caplog.text


def test_failed_delivery_logs_the_event_and_the_error_class_only(caplog):
    name = f"evt.{uuid4().hex[:8]}"
    marker = f"synthetic-{uuid4().hex}"

    def consumer(event_id, payload):
        raise ValueError(marker)

    registry.subscribe(name, "grader", consumer)
    with transaction.atomic():
        event_id = commands.publish(WHO, Event(name, {}))

    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match="event delivery failed"):
        deliver_event.run(str(event_id), name, {})

    assert f"event={event_id} type={name} error=ValueError" in caplog.text
    assert marker not in caplog.text
