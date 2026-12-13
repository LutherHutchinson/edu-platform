import logging
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import timedelta
from time import sleep
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.utils import timezone
from people import actor
from redis import Redis
from worker_support import prefork_worker, wait_until

from config.celery import app
from modules.operations import commands, registry, tasks, worker
from modules.operations.contracts import MAX_CRASHES, MAX_EVENT_ATTEMPTS, Event
from modules.operations.exceptions import Conflict, NotFound
from modules.operations.models import OutboxMessage
from modules.operations.relay import relay_outbox
from modules.operations.tasks import deliver_event, redeliver, relay_events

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
    row = OutboxMessage.objects.get(event_id=event_id)
    assert (row.delivered_at, row.attempts) == (None, MAX_CRASHES)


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


def next_round():
    """Один круг доставки: sweeper, relay и запуск потребителя по каждому отправленному сообщению."""
    worker.sweep()
    sent = []
    relay_outbox(sent.append)
    for row in sent:
        with suppress(RuntimeError):
            deliver_event.run(str(row.event_id), row.type, row.payload)
    return len(sent)


@pytest.fixture
def failing(settings):
    """Потребитель, который падает, пока в списке broken что-то есть."""
    settings.OPERATIONS_EVENT_REDELIVER_AFTER = 0
    calls, broken = [], [True]

    def consumer(event_id, payload):
        calls.append(event_id)
        if broken:
            raise ValueError

    name, event_id = publish(consumer)
    return name, event_id, calls, broken


def exhaust():
    for _ in range(MAX_EVENT_ATTEMPTS + 1):
        next_round()


# WORK-FR-019
def test_event_that_always_fails_is_not_redelivered_forever(failing, caplog):
    name, event_id, calls, _ = failing

    exhaust()

    assert next_round() == 0
    assert len(calls) == MAX_EVENT_ATTEMPTS
    assert OutboxMessage.objects.get(event_id=event_id).delivered_at is None
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == [f"event delivery stopped: event={event_id} type={name} attempts={MAX_EVENT_ATTEMPTS}"]

    # повтор Celery, оставшийся в очереди, потребителя уже не зовёт
    deliver_event.run(str(event_id), name, {})
    assert len(calls) == MAX_EVENT_ATTEMPTS


def test_stopped_event_is_delivered_again_on_request(failing, store):
    name, event_id, calls, broken = failing
    exhaust()
    store.set(f"operations:crashes:{event_id}", MAX_CRASHES, ex=60)
    broken.clear()

    redeliver(actor(), event_id)

    assert next_round() == 1
    assert len(calls) == MAX_EVENT_ATTEMPTS + 1
    assert OutboxMessage.objects.get(event_id=event_id).delivered_at is not None


def test_only_stopped_event_can_be_redelivered(failing):
    _, event_id, _, _ = failing

    with pytest.raises(Conflict):
        redeliver(actor(), event_id)
    with pytest.raises(NotFound):
        redeliver(actor(), uuid4())


def test_operator_lists_and_redelivers_stopped_events(failing, capsys):
    name, event_id, _, _ = failing
    call_command("redeliver_event")
    assert capsys.readouterr().out == ""
    exhaust()

    call_command("redeliver_event")
    out = capsys.readouterr().out
    assert str(event_id) in out and name in out

    call_command("redeliver_event", str(event_id))
    assert OutboxMessage.objects.get(event_id=event_id).attempts == 0
    with pytest.raises(CommandError, match="conflict"):
        call_command("redeliver_event", str(event_id))


def set_attempts(event_id, attempts):
    OutboxMessage.objects.filter(event_id=event_id).update(attempts=attempts)


# WORK-FR-019
def test_kill_on_the_last_run_stops_the_event(store, django_db_blocker, caplog):
    calls = f"crash.{uuid4().hex}"

    def poison(event_id, payload):
        store.incr(calls)
        store.expire(calls, 300)
        os.kill(os.getpid(), signal.SIGKILL)

    name, event_id = publish(poison)
    set_attempts(event_id, MAX_EVENT_ATTEMPTS - 1)

    with prefork_worker(django_db_blocker):
        relay_events()
        wait_until(lambda: int(store.get(calls) or 0) >= 1, timeout=60)
        wait_until(lambda: (store.llen("celery"), store.hlen("unacked")) == (0, 0), timeout=30)

    assert int(store.get(calls)) == 1
    assert [row[0] for row in commands.stopped_events(actor())] == [event_id]

    # вернувшееся из очереди сообщение обработал потомок, его лог не виден: повторяем тот же шаг здесь
    store.delete(f"operations:crashes:{event_id}")
    deliver_event.run(str(event_id), name, {})
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == [f"event delivery stopped: event={event_id} type={name} attempts={MAX_EVENT_ATTEMPTS}"]


def lock_waiters():
    with connection.cursor() as cur:
        # pg_stat_activity внутри транзакции отдаёт старый снимок, pg_locks всегда свежий
        cur.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
        return cur.fetchone()[0]


def claim_in_thread(event_id):
    try:
        return worker.claim(event_id)
    finally:
        connection.close()


def test_two_deliveries_cannot_both_take_the_last_run():
    _, event_id = publish(lambda event_id, payload: None)
    set_attempts(event_id, MAX_EVENT_ATTEMPTS - 1)

    with ThreadPoolExecutor(2) as pool:
        with transaction.atomic():
            OutboxMessage.objects.select_for_update().get(event_id=event_id)
            runs = [pool.submit(claim_in_thread, event_id) for _ in range(2)]
            wait_until(lambda: lock_waiters() == 2, timeout=10)
        results = [run.result(timeout=10) for run in runs]

    assert sorted(results, key=str) == [MAX_EVENT_ATTEMPTS, None]
    assert OutboxMessage.objects.get(event_id=event_id).attempts == MAX_EVENT_ATTEMPTS


def test_database_error_on_claim_does_not_spend_a_run():
    calls = []
    name, event_id = publish(lambda event_id, payload: calls.append(event_id))

    def run():
        try:
            with connection.cursor() as cur:
                cur.execute("SET lock_timeout = '200ms'")
            deliver_event.run(str(event_id), name, {})
        finally:
            connection.close()

    with transaction.atomic(), ThreadPoolExecutor(1) as pool:
        OutboxMessage.objects.select_for_update().get(event_id=event_id)
        with pytest.raises(RuntimeError, match="event delivery failed"):
            pool.submit(run).result(timeout=10)

    row = OutboxMessage.objects.get(event_id=event_id)
    assert (calls, row.attempts, row.delivered_at) == ([], 0, None)


@pytest.mark.parametrize(
    ("attempts", "age", "resent"),
    [
        (0, 130, True),
        (6, 130, True),
        (7, 130, False),
        (12, 250, True),
        (13, 250, False),
        (18, 490, True),
        (19, 490, False),
        (24, 970, True),
        (25, 970, True),
        (25, 950, False),
        (MAX_EVENT_ATTEMPTS, 10000, False),
    ],
)
def test_pause_between_deliveries_grows_with_runs(settings, attempts, age, resent):
    settings.OPERATIONS_EVENT_REDELIVER_AFTER = 120
    _, event_id = publish(lambda event_id, payload: None)
    set_attempts(event_id, attempts)
    OutboxMessage.objects.filter(event_id=event_id).update(published_at=timezone.now() - timedelta(seconds=age))

    worker.sweep()

    assert (OutboxMessage.objects.get(event_id=event_id).published_at is None) is resent


def test_redelivery_without_redis_changes_nothing(failing, monkeypatch, caplog):
    _, event_id, _, _ = failing
    exhaust()

    with monkeypatch.context() as patched:
        patched.setattr(tasks, "_store", Redis.from_url("redis://127.0.0.1:1/0"))
        with pytest.raises(CommandError, match="redis is not available"):
            call_command("redeliver_event", str(event_id))
    assert OutboxMessage.objects.get(event_id=event_id).attempts == MAX_EVENT_ATTEMPTS

    call_command("redeliver_event", str(event_id))
    assert OutboxMessage.objects.get(event_id=event_id).attempts == 0
    assert f"event redelivery requested: event={event_id}" in caplog.text


def test_all_stopped_events_are_redelivered_at_once(settings, capsys):
    ids = [publish(lambda event_id, payload: None)[1] for _ in range(3)]
    for event_id in ids[:2]:
        set_attempts(event_id, MAX_EVENT_ATTEMPTS)

    call_command("redeliver_event", "--all")

    assert capsys.readouterr().out == "events queued: 2\n"
    assert commands.stopped_events(actor()) == []
    with pytest.raises(CommandError):
        call_command("redeliver_event", str(ids[0]), "--all")


# доставка снимает только свою отметку: чужие незавершённые и погибшие остаются в счёте
@pytest.mark.parametrize("before", [2, MAX_CRASHES])
def test_a_delivery_removes_only_its_own_crash_mark(store, before):
    name, event_id = publish(lambda event_id, payload: None)
    key = f"operations:crashes:{event_id}"
    store.set(key, before, ex=60)

    deliver_event.run(str(event_id), name, {})

    assert int(store.get(key)) == before
    assert 0 < store.ttl(key) <= 60
