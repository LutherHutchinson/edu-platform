"""G1-08 на настоящих PostgreSQL, Redis и Celery-воркере: eager-режим не используется."""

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
from modules.operations.models import OutboxMessage
from modules.operations.tasks import execute_operation, relay_events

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
def running_worker():
    with start_worker(app, perform_ping_check=False, loglevel="WARNING"):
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
