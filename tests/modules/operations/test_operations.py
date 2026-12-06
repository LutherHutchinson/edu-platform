from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
from people import actor

from modules.operations import commands
from modules.operations.exceptions import Conflict, IdempotencyMismatch, NotFound, ValidationError
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

HASH = "a" * 64


def begin(key="k1", kind="test.kind", payload=HASH, who=None):
    return commands.begin(who or WHO, kind, key, payload)


WHO = actor()


def running():
    op = begin()
    return op, commands.start(WHO, op.uuid)


# F-OPS-01
def test_begin_creates_queued_operation():
    op = begin()

    assert op.status == "queued"
    assert (op.kind, op.key) == ("test.kind", "k1")
    assert op.attempts == 0
    assert Operation.objects.get(uuid=op.uuid).payload_hash == HASH


# F-OPS-02
def test_same_key_and_hash_return_the_same_operation():
    first = begin()
    second = begin()

    assert first.uuid == second.uuid
    assert Operation.objects.count() == 1


# F-OPS-03
def test_same_key_with_other_hash_is_a_mismatch():
    first = begin()

    with pytest.raises(IdempotencyMismatch):
        begin(payload="b" * 64)

    assert Operation.objects.get().uuid == first.uuid


def test_key_is_scoped_by_actor_and_kind():
    begin()

    begin(who=actor())
    begin(kind="other.kind")

    assert Operation.objects.count() == 3


def test_system_actor_without_user_has_its_own_scope():
    system = type(WHO)(user_uuid=None, correlation_id=uuid4())

    first = begin(who=system)
    second = begin(who=system)

    assert first.uuid == second.uuid
    assert Operation.objects.filter(actor_uuid=None).count() == 1


# F-OPS-05
def test_start_moves_to_running_and_counts_the_attempt():
    op = begin()

    attempt = commands.start(WHO, op.uuid)

    row = Operation.objects.get(uuid=op.uuid)
    assert (attempt, row.status, row.attempts) == (1, "running", 1)
    assert row.heartbeat_at is not None


def test_start_twice_is_a_conflict():
    op, _ = running()

    with pytest.raises(Conflict):
        commands.start(WHO, op.uuid)

    assert Operation.objects.get().attempts == 1


def test_unknown_operation_is_not_found():
    with pytest.raises(NotFound):
        commands.start(WHO, uuid4())


def test_heartbeat_moves_the_mark_forward():
    op, attempt = running()
    Operation.objects.update(heartbeat_at=None)

    commands.heartbeat(WHO, op.uuid, attempt)

    assert Operation.objects.get().heartbeat_at is not None


# F-OPS-07
def test_succeed_stores_result_ref():
    op, attempt = running()

    commands.succeed(WHO, op.uuid, attempt, "obj-1")

    row = Operation.objects.get()
    assert (row.status, row.result_ref) == ("succeeded", "obj-1")


def test_fail_stores_error_code():
    op, attempt = running()

    commands.fail(WHO, op.uuid, attempt, "boom")

    row = Operation.objects.get()
    assert (row.status, row.error_code) == ("failed", "boom")


def test_mark_unknown_from_running():
    op, attempt = running()

    commands.mark_unknown(WHO, op.uuid, attempt)

    assert Operation.objects.get().status == "unknown"


# F-OPS-08
@pytest.mark.parametrize("final", ["succeed", "fail"])
@pytest.mark.parametrize("later", ["succeed", "fail", "heartbeat", "mark_unknown"])
def test_terminal_operation_does_not_move(final, later):
    op, attempt = running()
    args = {"succeed": ("r",), "fail": ("c",), "heartbeat": (), "mark_unknown": ()}
    getattr(commands, final)(WHO, op.uuid, attempt, *args[final])
    before = Operation.objects.values().get()

    with pytest.raises(Conflict):
        getattr(commands, later)(WHO, op.uuid, attempt, *args[later])

    assert Operation.objects.values().get() == before


@pytest.mark.parametrize("name", ["succeed", "fail", "heartbeat", "mark_unknown"])
def test_stale_attempt_is_refused(name):
    op, attempt = running()
    extra = {"succeed": ("r",), "fail": ("c",), "heartbeat": (), "mark_unknown": ()}[name]
    before = Operation.objects.values().get()

    with pytest.raises(Conflict):
        getattr(commands, name)(WHO, op.uuid, attempt + 1, *extra)

    assert Operation.objects.values().get() == before


@pytest.mark.parametrize("name", ["succeed", "fail", "heartbeat", "mark_unknown"])
def test_queued_operation_cannot_be_finished(name):
    op = begin()
    extra = {"succeed": ("r",), "fail": ("c",), "heartbeat": (), "mark_unknown": ()}[name]

    with pytest.raises(Conflict):
        getattr(commands, name)(WHO, op.uuid, 0, *extra)

    assert Operation.objects.get().status == "queued"


def test_unknown_may_not_be_started_directly():
    op, attempt = running()
    commands.mark_unknown(WHO, op.uuid, attempt)

    with pytest.raises(Conflict):
        commands.start(WHO, op.uuid)


# F-OPS-19
def test_app_role_cannot_delete_operations():
    begin()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    commands.begin(WHO, "test.kind", "k2", HASH)

    with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("DELETE FROM operations_operation")


def test_row_holds_no_payload_columns():
    names = {f.name for f in Operation._meta.get_fields()}

    assert not {"payload", "sql", "data", "text"} & names


@pytest.mark.parametrize(
    "kind, key, payload",
    [("", "k", HASH), ("test.kind", "", HASH), ("k" * 51, "k", HASH), ("test.kind", "k" * 101, HASH)]
    + [("test.kind", "k", bad) for bad in ("", "a" * 63, "A" * 64, "z" * 64)],
)
def test_begin_validates_input(kind, key, payload):
    with pytest.raises(ValidationError):
        commands.begin(WHO, kind, key, payload)

    assert not Operation.objects.exists()
