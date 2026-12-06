from time import sleep

import pytest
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


def test_broker_down_at_begin_does_not_lose_the_operation(monkeypatch):
    def down(operation):
        raise ConnectionError("redis is down")

    monkeypatch.setattr("modules.operations.dispatch.deliver", down)

    op = commands.begin(WHO, "resilience.any", "k", HASH)

    assert Operation.objects.get(uuid=op.uuid).status == "queued"
