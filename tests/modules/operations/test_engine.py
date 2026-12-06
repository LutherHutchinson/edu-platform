from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone
from people import actor

from modules.operations import commands, registry, worker
from modules.operations.contracts import DONE, NOT_DONE, UNDETERMINED, Outcome
from modules.operations.exceptions import Conflict, HandlerFailed, NotFound
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

WHO = actor()
HASH = "a" * 64


def kind(handler=None, reconcile=None, retry_safe=False):
    """Новый вид на каждый тест: реестр живёт в памяти процесса."""
    name = f"test.{uuid4().hex[:10]}"
    registry.register(
        name,
        handler or (lambda op, attempt, beat: "result"),
        reconcile or (lambda op: Outcome(UNDETERMINED)),
        retry_safe,
    )
    return name


def queued(name):
    return commands.begin(WHO, name, uuid4().hex, HASH)


def unknown(name):
    op = queued(name)
    attempt = commands.start(WHO, op.uuid)
    commands.mark_unknown(WHO, op.uuid, attempt)
    return op


def row(op):
    return Operation.objects.get(uuid=op.uuid)


def test_register_twice_is_refused():
    name = kind()

    with pytest.raises(Conflict):
        registry.register(name, lambda *a: "", lambda op: Outcome(DONE), False)


def test_execute_runs_the_handler_and_succeeds():
    seen = []
    name = kind(lambda op, attempt, beat: seen.append((op.kind, attempt)) or "obj-7")
    op = queued(name)

    worker.execute(op.uuid)

    assert seen == [(name, 1)]
    assert (row(op).status, row(op).result_ref) == ("succeeded", "obj-7")


def test_handler_can_send_heartbeats():
    seen = []

    def handler(op, attempt, beat):
        Operation.objects.update(heartbeat_at=None)
        beat()
        seen.append(Operation.objects.get().heartbeat_at)
        return "ok"

    op = queued(kind(handler))

    worker.execute(op.uuid)

    assert row(op).status == "succeeded"
    assert seen[0] is not None


def test_handler_failure_with_code_means_failed():
    def handler(op, attempt, beat):
        raise HandlerFailed("bad_input")

    op = queued(kind(handler))

    worker.execute(op.uuid)

    assert (row(op).status, row(op).error_code) == ("failed", "bad_input")


def test_unexpected_error_means_unknown_not_failed():
    def handler(op, attempt, beat):
        raise RuntimeError("lost connection")

    op = queued(kind(handler))

    worker.execute(op.uuid)

    assert row(op).status == "unknown"


def test_second_delivery_does_nothing():
    calls = []
    op = queued(kind(lambda op, attempt, beat: calls.append(1) or "r"))

    worker.execute(op.uuid)
    worker.execute(op.uuid)

    assert calls == [1]
    assert row(op).attempts == 1


def test_delivery_of_a_missing_operation_is_ignored():
    worker.execute(uuid4())


def test_unregistered_kind_goes_unknown_not_failed():
    # воркер без нужных модулей: технический сбой, не академический отказ
    op = commands.begin(WHO, "nobody.knows", "k", HASH)

    worker.execute(op.uuid)

    assert (row(op).status, row(op).error_code) == ("unknown", "")


# F-OPS-09
def test_sweep_marks_silent_running_operations_unknown():
    op = queued(kind())
    commands.start(WHO, op.uuid)
    Operation.objects.update(heartbeat_at=timezone.now() - timedelta(seconds=120))

    worker.sweep()

    assert row(op).status == "unknown"


def test_sweep_keeps_a_live_running_operation():
    op = queued(kind())
    commands.start(WHO, op.uuid)

    worker.sweep()

    assert row(op).status == "running"


# F-OPS-10
def test_reconcile_done_succeeds_without_rerun():
    calls = []
    name = kind(lambda *a: calls.append(1), lambda op: Outcome(DONE, "found"))
    op = unknown(name)

    commands.reconcile(WHO, op.uuid)

    assert (row(op).status, row(op).result_ref, calls) == ("succeeded", "found", [])


def test_reconcile_not_done_requeues_a_retry_safe_kind():
    op = unknown(kind(reconcile=lambda op: Outcome(NOT_DONE), retry_safe=True))

    commands.reconcile(WHO, op.uuid)

    assert row(op).status == "queued"
    assert commands.start(WHO, op.uuid) == 2


def test_reconcile_not_done_fails_a_kind_that_is_not_retry_safe():
    op = unknown(kind(reconcile=lambda op: Outcome(NOT_DONE)))

    commands.reconcile(WHO, op.uuid)

    assert (row(op).status, row(op).error_code) == ("failed", "not_done")


def test_reconcile_undetermined_leaves_unknown():
    op = unknown(kind())

    commands.reconcile(WHO, op.uuid)

    assert row(op).status == "unknown"


def test_reconcile_of_a_kind_nobody_registered_is_not_found():
    op = commands.begin(WHO, "nobody.knows", "k", HASH)
    Operation.objects.update(status="unknown")

    with pytest.raises(NotFound):
        commands.reconcile(WHO, op.uuid)


@pytest.mark.parametrize("status", ["queued", "running", "succeeded", "failed"])
def test_reconcile_needs_an_unknown_operation(status):
    op = queued(kind(reconcile=lambda op: Outcome(DONE)))
    Operation.objects.update(status=status)

    with pytest.raises(Conflict):
        commands.reconcile(WHO, op.uuid)

    assert row(op).status == status


def test_sweep_reconciles_unknown_operations():
    op = unknown(kind(reconcile=lambda op: Outcome(DONE, "x")))

    worker.sweep()

    assert row(op).status == "succeeded"


def test_sweep_survives_a_broken_reconcile_and_goes_on():
    def broken(op):
        raise RuntimeError("check failed")

    bad = unknown(kind(reconcile=broken))
    good = unknown(kind(reconcile=lambda op: Outcome(DONE, "x")))

    worker.sweep()

    assert (row(bad).status, row(good).status) == ("unknown", "succeeded")


def test_sweep_redelivers_old_queued_operations(monkeypatch):
    sent = []
    monkeypatch.setattr(worker, "dispatch", lambda uuid: sent.append(uuid))
    old, fresh = queued(kind()), queued(kind())
    Operation.objects.filter(uuid=old.uuid).update(updated_at=timezone.now() - timedelta(seconds=300))

    worker.sweep()

    assert sent == [old.uuid]
    assert fresh.uuid not in sent


# F-OPS-01
def test_begin_dispatches_only_a_new_operation_after_commit(monkeypatch, django_capture_on_commit_callbacks):
    sent = []
    monkeypatch.setattr("modules.operations.dispatch.deliver", lambda uuid: sent.append(uuid))

    with django_capture_on_commit_callbacks(execute=True):
        first = commands.begin(WHO, "k.kind", "same", HASH)
        commands.begin(WHO, "k.kind", "same", HASH)

    assert sent == [first.uuid]


def test_nothing_is_dispatched_before_the_commit(monkeypatch, django_capture_on_commit_callbacks):
    sent = []
    monkeypatch.setattr("modules.operations.dispatch.deliver", lambda uuid: sent.append(uuid))

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        commands.begin(WHO, "k.kind", "x", HASH)

    assert sent == [] and len(callbacks) == 1


def test_expire_does_not_touch_an_operation_that_beat_after_the_snapshot():
    op = queued(kind())
    attempt = commands.start(WHO, op.uuid)

    assert worker.expire(op.uuid, attempt, timezone.now() - timedelta(seconds=60)) is False
    assert row(op).status == "running"
    assert worker.expire(op.uuid, attempt, timezone.now() + timedelta(seconds=60)) is True
    assert row(op).status == "unknown"


def test_sweep_refreshes_the_mark_of_a_redelivered_operation(monkeypatch):
    sent = []
    monkeypatch.setattr(worker, "dispatch", lambda uuid: sent.append(uuid))
    op = queued(kind())
    Operation.objects.update(updated_at=timezone.now() - timedelta(seconds=300))

    worker.sweep()
    worker.sweep()

    assert sent == [op.uuid]


def test_reconcile_refuses_an_unknown_outcome_state():
    op = unknown(kind(reconcile=lambda op: Outcome("maybe")))

    with pytest.raises(ValueError):
        commands.reconcile(WHO, op.uuid)

    assert row(op).status == "unknown"


@pytest.mark.parametrize("result", [None, 7, "r" * 201])
def test_invalid_result_ref_means_unknown_not_stuck_running(result):
    op = queued(kind(lambda op, attempt, beat: result))

    worker.execute(op.uuid)

    assert row(op).status == "unknown"


def test_base_exception_leaves_the_operation_running_for_the_sweeper():
    def handler(op, attempt, beat):
        raise SystemExit

    op = queued(kind(handler))

    with pytest.raises(SystemExit):
        worker.execute(op.uuid)

    assert row(op).status == "running"
    Operation.objects.update(heartbeat_at=timezone.now() - timedelta(seconds=120))
    worker.sweep()
    assert row(op).status == "unknown"


def test_handler_error_text_and_traceback_stay_out_of_the_log(caplog):
    def handler(op, attempt, beat):
        raise RuntimeError("SELECT secret FROM student_answers")

    op = queued(kind(handler))

    with caplog.at_level("DEBUG"):
        worker.execute(op.uuid)

    assert "SELECT secret" not in caplog.text
    assert "Traceback" not in caplog.text
    assert str(op.uuid) in caplog.text and "RuntimeError" in caplog.text
