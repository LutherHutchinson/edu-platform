from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
from people import actor

from modules.operations import commands
from modules.operations.contracts import Event
from modules.operations.exceptions import ValidationError
from modules.operations.models import InboxMessage, OutboxMessage
from modules.operations.relay import relay_outbox

pytestmark = pytest.mark.django_db

WHO = actor()


def event(kind="submission.accepted", **payload):
    return Event(kind, payload or {"n": 1})


# F-OPS-11
def test_publish_writes_one_message_with_event_id():
    event_id = commands.publish(WHO, event())

    row = OutboxMessage.objects.get()
    assert (row.event_id, row.type, row.payload) == (event_id, "submission.accepted", {"n": 1})
    assert row.published_at is None


@pytest.mark.django_db(transaction=True)
def test_publish_outside_a_transaction_is_refused():
    with pytest.raises(RuntimeError):
        commands.publish(WHO, event())

    assert not OutboxMessage.objects.exists()


def test_rollback_of_the_caller_drops_the_message():
    with pytest.raises(ZeroDivisionError), transaction.atomic():
        commands.publish(WHO, event())
        1 / 0

    assert not OutboxMessage.objects.exists()


@pytest.mark.parametrize("kind", ["", "k" * 101])
def test_publish_validates_type(kind):
    with pytest.raises(ValidationError):
        commands.publish(WHO, Event(kind, {}))

    assert not OutboxMessage.objects.exists()


def test_event_ids_differ():
    assert commands.publish(WHO, event()) != commands.publish(WHO, event())


# F-OPS-14
def test_once_is_true_first_and_false_after():
    event_id = uuid4()

    assert commands.once(WHO, "grader", event_id) is True
    assert commands.once(WHO, "grader", event_id) is False
    assert InboxMessage.objects.count() == 1


def test_once_is_scoped_by_consumer():
    event_id = uuid4()

    assert commands.once(WHO, "grader", event_id)
    assert commands.once(WHO, "notifier", event_id)


@pytest.mark.django_db(transaction=True)
def test_once_outside_a_transaction_is_refused():
    with pytest.raises(RuntimeError):
        commands.once(WHO, "grader", uuid4())


def test_relay_sends_pending_and_marks_them():
    ids = [commands.publish(WHO, event(n=i)) for i in range(3)]
    sent = []

    count = relay_outbox(lambda row: sent.append(row.event_id))

    assert count == 3
    assert sent == ids
    assert not OutboxMessage.objects.filter(published_at__isnull=True).exists()


def test_relay_skips_published_messages():
    commands.publish(WHO, event())
    relay_outbox(lambda row: None)
    sent = []

    assert relay_outbox(lambda row: sent.append(row)) == 0
    assert sent == []


def test_relay_stops_on_send_error_and_keeps_the_rest():
    ids = [commands.publish(WHO, event(n=i)) for i in range(3)]

    def send(row):
        if row.event_id == ids[1]:
            raise ConnectionError("broker down")

    count = relay_outbox(send)

    assert count == 1
    pending = OutboxMessage.objects.filter(published_at__isnull=True).values_list("event_id", flat=True)
    assert set(pending) == {ids[1], ids[2]}


# F-OPS-13
def test_crash_after_send_repeats_the_message_with_the_same_id():
    event_id = commands.publish(WHO, event())
    sent = []

    def send(row):
        sent.append(row.event_id)
        if len(sent) == 1:
            raise SystemExit

    with pytest.raises(SystemExit):
        relay_outbox(send)
    relay_outbox(send)

    assert sent == [event_id, event_id]
    assert OutboxMessage.objects.get().published_at is not None


# F-OPS-19
def test_app_role_has_minimal_rights_on_outbox_and_inbox():
    event_id = commands.publish(WHO, event())
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
    commands.publish(WHO, event())
    commands.once(WHO, "grader", uuid4())
    relay_outbox(lambda row: None)

    for sql in (
        "DELETE FROM operations_outboxmessage",
        "DELETE FROM operations_inboxmessage",
        "UPDATE operations_outboxmessage SET payload = '{}'",
        "UPDATE operations_outboxmessage SET event_id = gen_random_uuid()",
        "UPDATE operations_inboxmessage SET consumer = 'x'",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(sql)

    assert OutboxMessage.objects.get(event_id=event_id).published_at is not None
