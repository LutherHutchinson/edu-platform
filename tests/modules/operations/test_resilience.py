from time import sleep

import pytest
from django.db import OperationalError
from people import actor

from modules.operations import commands, registry, worker
from modules.operations.contracts import UNDETERMINED, Outcome
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed")

WHO = actor()
HASH = "a" * 64


def test_long_handler_keeps_itself_alive_with_heartbeats(settings):
    settings.OPERATIONS_HEARTBEAT_EVERY = 0.1
    marks = []

    def handler(op, attempt, beat):
        marks.append(Operation.objects.get(uuid=op.uuid).heartbeat_at)
        sleep(0.8)
        marks.append(Operation.objects.get(uuid=op.uuid).heartbeat_at)
        return "ok"

    registry.register("resilience.slow", handler, lambda op: Outcome(UNDETERMINED))
    op = commands.begin(WHO, "resilience.slow", "k", HASH)

    worker.execute(op.uuid)

    assert marks[1] > marks[0]
    assert Operation.objects.get(uuid=op.uuid).status == "succeeded"


# занятый пул даёт OperationalError: пульс пропускает такт, а не умирает
def test_heartbeat_survives_a_database_error(settings, monkeypatch):
    settings.OPERATIONS_HEARTBEAT_EVERY = 0.1
    beat_once, calls = commands.heartbeat, []

    def flaky(*args):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("pool timeout")
        beat_once(*args)

    monkeypatch.setattr(commands, "heartbeat", flaky)

    def handler(op, attempt, beat):
        sleep(0.8)
        return "ok"

    registry.register("resilience.flaky", handler, lambda op: Outcome(UNDETERMINED))
    op = commands.begin(WHO, "resilience.flaky", "k", HASH)

    worker.execute(op.uuid)

    assert len(calls) > 1


def test_broker_down_at_begin_does_not_lose_the_operation(monkeypatch):
    def down(operation):
        raise ConnectionError("redis is down")

    monkeypatch.setattr("modules.operations.dispatch.deliver", down)

    op = commands.begin(WHO, "resilience.any", "k", HASH)

    assert Operation.objects.get(uuid=op.uuid).status == "queued"
