import multiprocessing
from time import sleep
from uuid import uuid4

import pytest
from django.conf import settings as conf
from people import actor
from redis import Redis
from worker_support import kill, wait_for, worker_process

from config.celery import app
from modules.operations import commands, registry, worker
from modules.operations.contracts import DONE, NOT_DONE, Outcome
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed")


@pytest.fixture(autouse=True)
def clean_queue():
    app.control.purge()
    yield
    app.control.purge()


def register_kind(reached, *, die_after_effect, retry_safe):
    """Эффект считается в Redis: он переживает процесс; первая попытка замирает и ждёт SIGKILL."""
    name = f"kill.{uuid4().hex[:10]}"
    store = Redis.from_url(conf.CELERY_BROKER_URL)

    def handler(op, attempt, beat):
        if attempt == 1 and not die_after_effect:
            reached.set()
            sleep(600)
        store.incr(name)
        store.expire(name, 300)
        if attempt == 1:
            reached.set()
            sleep(600)
        return "done"

    def reconcile(op):
        return Outcome(DONE, "found") if store.get(name) else Outcome(NOT_DONE)

    registry.register(name, handler, reconcile, retry_safe)
    return name, lambda: int(store.get(name) or 0)


# AC-009-16
@pytest.mark.parametrize(
    ("die_after_effect", "retry_safe", "status", "effects", "attempts"),
    [
        (True, True, "succeeded", 1, 1),
        (True, False, "succeeded", 1, 1),
        (False, True, "succeeded", 1, 2),
        (False, False, "failed", 0, 1),
    ],
    ids=["after_effect-safe", "after_effect-unsafe", "before_effect-safe", "before_effect-unsafe"],
)
def test_killed_worker_never_repeats_the_effect(
    die_after_effect, retry_safe, status, effects, attempts, django_db_blocker, settings
):
    reached = multiprocessing.get_context("fork").Event()
    kind, count = register_kind(reached, die_after_effect=die_after_effect, retry_safe=retry_safe)

    with worker_process(django_db_blocker) as doomed:
        op = commands.begin(actor(), kind, uuid4().hex, "a" * 64)
        assert reached.wait(60)
        kill(doomed)
    assert Operation.objects.get(uuid=op.uuid).status == "running"

    settings.OPERATIONS_STALE_AFTER = 0
    with worker_process(django_db_blocker):
        worker.sweep()
        wait_for(op.uuid, status, timeout=30)

    done = Operation.objects.get(uuid=op.uuid)
    assert (count(), done.attempts) == (effects, attempts)
