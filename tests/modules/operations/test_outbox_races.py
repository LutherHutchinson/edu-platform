from time import sleep
from uuid import uuid4

import pytest
from django.db import transaction
from people import actor
from test_operations_races import together

from modules.operations import commands
from modules.operations.contracts import Event
from modules.operations.models import InboxMessage, OutboxMessage
from modules.operations.relay import relay_outbox

pytestmark = pytest.mark.usefixtures("committed")

WHO = actor()


# F-OPS-12
@pytest.mark.parametrize("attempt", range(3))
def test_two_relays_send_each_message_once(attempt):
    for i in range(6):
        with transaction.atomic():
            commands.publish(WHO, Event("t", {"n": i}))
    sent = []

    def send(row):
        sleep(0.05)
        sent.append(row.event_id)

    together(lambda: relay_outbox(send))

    assert len(sent) == 6 == len(set(sent))
    assert not OutboxMessage.objects.filter(published_at__isnull=True).exists()


# F-OPS-15
@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_once_gives_one_true(attempt):
    event_id = uuid4()

    def consume():
        with transaction.atomic():
            return commands.once(WHO, "grader", event_id)

    results = together(consume, 4)

    assert sorted(results) == [False, False, False, True]
    assert InboxMessage.objects.count() == 1


def test_rollback_of_the_consumer_releases_the_event():
    event_id = uuid4()

    with pytest.raises(ZeroDivisionError), transaction.atomic():
        assert commands.once(WHO, "grader", event_id)
        raise ZeroDivisionError

    with transaction.atomic():
        assert commands.once(WHO, "grader", event_id)


def test_publish_outside_a_transaction_is_refused():
    with pytest.raises(RuntimeError):
        commands.publish(WHO, Event("t", {}))

    assert not OutboxMessage.objects.exists()


def test_once_outside_a_transaction_is_refused():
    with pytest.raises(RuntimeError):
        commands.once(WHO, "grader", uuid4())

    assert not InboxMessage.objects.exists()
