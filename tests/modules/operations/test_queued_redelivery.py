"""Повторная доставка ждущих операций: пауза растёт, чтобы очередь не забивалась копиями."""

from datetime import timedelta

import pytest
from django.utils import timezone
from people import actor

from modules.operations import commands, worker
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db


@pytest.fixture
def sent(monkeypatch, settings):
    settings.OPERATIONS_REDELIVER_AFTER = 30
    seen = []
    monkeypatch.setattr(worker, "dispatch", seen.append)
    return seen


def queued(created_ago, updated_ago, attempts=0):
    op = commands.begin(actor(), "backlog.kind", f"k{created_ago}-{updated_ago}-{attempts}", "a" * 64)
    now = timezone.now()
    Operation.objects.filter(uuid=op.uuid).update(
        created_at=now - timedelta(seconds=created_ago),
        updated_at=now - timedelta(seconds=updated_ago),
        attempts=attempts,
    )
    return op.uuid


@pytest.mark.parametrize(
    ("created_ago", "updated_ago", "resent"),
    [
        (31, 31, True),  # первая доставка потерялась
        (100, 40, False),  # прошлый повтор был на 60-й секунде, пауза теперь 60
        (130, 70, True),
        (5000, 250, True),  # пауза не растёт дальше восьми порогов
    ],
)
def test_the_pause_between_redeliveries_doubles(sent, created_ago, updated_ago, resent):
    op = queued(created_ago, updated_ago)

    worker.sweep()

    assert sent == ([op] if resent else [])


# после захвата доставка новая, копить паузу за время прошлой работы нельзя
def test_an_operation_requeued_after_a_run_is_resent_at_once(sent):
    op = queued(600, 40, attempts=1)

    worker.sweep()

    assert sent == [op]
