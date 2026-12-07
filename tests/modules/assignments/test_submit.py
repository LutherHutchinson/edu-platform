from datetime import timedelta
from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from course_support import ADMIN, enroll, interval
from django.utils import timezone
from people import guest

from modules.assignments import commands
from modules.assignments.exceptions import (
    Closed,
    Conflict,
    Forbidden,
    IdempotencyMismatch,
    NotFound,
    TooLate,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.assignments.models import Attempt
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands as courses
from modules.courses.contracts import DeadlineScope, Target
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

DEDUCTION = {"percent_per_day": 10, "max_penalty": 50}


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


def started(env, answers=(("main", "SELECT 1"),)):
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    for slot, text in answers:
        commands.save_answer(env.student, ref.uuid, slot, text, None)
    return ref


def submit(env, ref, revision=1, key=None, who=None):
    return commands.accept_submit(who or env.student, ref.uuid, revision, key or uuid4().hex)


def set_due(env, due, cutoff=None, user=None):
    scope = DeadlineScope(env.offering.uuid, env.offering.group_uuids[0], user)
    return courses.set_deadline(env.teacher, scope, env.assignment.uuid, due, cutoff, "срок", None)


def set_policy(env, mode, params=None):
    commands.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, mode, params or {}, None)


def hours(n):
    return timezone.now() + timedelta(hours=n)


def operations():
    return Operation.objects.filter(kind="assignments.submit")


# F-SUB-01
def test_accept_fixes_the_request_time_the_draft_hash_and_the_key_and_makes_one_operation():
    env = attempt_setup()
    ref = started(env)
    before = timezone.now()

    op = submit(env, ref, 1, "key-1")

    row = Attempt.objects.get(uuid=ref.uuid)
    assert op.kind == "assignments.submit"
    assert (row.status, row.submit_key, row.submit_operation) == ("submitting", "key-1", op.uuid)
    assert before <= row.submit_accepted_at <= timezone.now()
    assert len(row.submit_content_hash) == 64
    assert operations().count() == 1
    events = audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))
    assert [e.action for e in events] == ["attempt.started", "attempt.submit_accepted"]
    assert "SELECT 1" not in repr(events)


def test_draft_is_closed_for_changes_after_the_request_is_accepted():
    env = attempt_setup()
    ref = started(env)
    submit(env, ref)

    with pytest.raises(Conflict):
        commands.save_answer(env.student, ref.uuid, "main", "SELECT 2", 1)


# F-SUB-02, AC-009-05
def test_stale_draft_revision_is_a_conflict_and_changes_nothing():
    env = attempt_setup()
    ref = started(env)
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 2", 1)

    with pytest.raises(VersionConflict):
        submit(env, ref, revision=1)

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    assert operations().count() == 0


def test_expected_revision_is_the_sum_of_the_slot_revisions():
    env = attempt_setup()
    ref = started(env, answers=(("a", "1"), ("b", "2")))
    commands.save_answer(env.student, ref.uuid, "a", "3", 1)

    with pytest.raises(VersionConflict):
        submit(env, ref, revision=2)
    submit(env, ref, revision=3)


def test_empty_draft_has_revision_zero():
    env = attempt_setup()
    ref = started(env, answers=())

    assert submit(env, ref, revision=0).kind == "assignments.submit"


# F-SUB-02, AC-009-04
def test_foreign_and_unknown_attempts_are_not_found():
    env = attempt_setup()
    ref = started(env)
    other = enroll(env.offering, env.teacher)

    with pytest.raises(NotFound):
        submit(env, ref, who=other)
    with pytest.raises(NotFound):
        commands.accept_submit(env.student, uuid4(), 1, uuid4().hex)
    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"


def test_anonymous_actor_is_forbidden():
    env = attempt_setup()
    ref = started(env)

    with pytest.raises(Forbidden):
        submit(env, ref, who=guest())


@pytest.mark.parametrize("revision", ["1", -1, 1.5, True, None])
def test_revision_must_be_a_non_negative_integer(revision):
    env = attempt_setup()
    ref = started(env)

    with pytest.raises(ValidationError):
        commands.accept_submit(env.student, ref.uuid, revision, uuid4().hex)


@pytest.mark.parametrize("key", ["", "k" * 101, 7, None, "k\x00"])
def test_idempotency_key_must_be_a_short_string(key):
    env = attempt_setup()
    ref = started(env)

    with pytest.raises(ValidationError):
        commands.accept_submit(env.student, ref.uuid, 1, key)


# решение 2 паспорта: до G1-06 функция выключена
def test_submission_is_off_by_default_and_changes_nothing(settings):
    settings.SUBMIT_WITH_DB_ENABLED = False
    env = attempt_setup()
    ref = started(env)

    with pytest.raises(Unavailable):
        submit(env, ref)

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    assert operations().count() == 0


# F-SUB-03
def test_closed_assignment_refuses_the_request():
    env = attempt_setup()
    ref = started(env)
    opens, closes = interval(start=-3, hours=1)
    target = Target("assignment", env.assignment.uuid)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, opens, closes, 1)

    with pytest.raises(Closed):
        submit(env, ref)

    assert operations().count() == 0


def test_after_the_due_time_a_manual_policy_refuses_without_a_personal_extension():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-2))
    set_policy(env, "manual")

    with pytest.raises(TooLate):
        submit(env, ref)

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    assert operations().count() == 0


def test_without_a_late_policy_the_late_request_is_refused_like_manual():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-2))

    with pytest.raises(TooLate):
        submit(env, ref)


def test_after_the_cutoff_the_request_is_refused_under_any_policy():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-5), cutoff=hours(-1))
    set_policy(env, "deduction", DEDUCTION)

    with pytest.raises(TooLate):
        submit(env, ref)


def test_without_a_deadline_the_request_is_on_time():
    env = attempt_setup()
    ref = started(env)

    assert submit(env, ref).kind == "assignments.submit"


# F-SUB-04
@pytest.mark.parametrize(("mode", "params"), [("deduction", DEDUCTION), ("cap", {"cap_percent": 60})])
def test_penalty_and_cap_policies_accept_a_late_request(mode, params):
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-2))
    set_policy(env, mode, params)

    assert submit(env, ref).kind == "assignments.submit"
    assert Attempt.objects.get(uuid=ref.uuid).status == "submitting"


def test_request_before_the_due_time_is_accepted():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(1))
    set_policy(env, "manual")

    assert submit(env, ref).kind == "assignments.submit"


def test_personal_extension_makes_a_request_after_the_group_due_time_acceptable():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-2))
    set_due(env, hours(1), user=env.student.user_uuid)
    set_policy(env, "manual")

    assert submit(env, ref).kind == "assignments.submit"


def test_expired_personal_extension_does_not_help():
    env = attempt_setup()
    ref = started(env)
    set_due(env, hours(-3))
    set_due(env, hours(-1), user=env.student.user_uuid)
    set_policy(env, "manual")

    with pytest.raises(TooLate):
        submit(env, ref)


# F-SUB-05, AC-009-13
def test_the_same_key_returns_the_same_operation_and_makes_no_second_one():
    env = attempt_setup()
    ref = started(env)

    first = submit(env, ref, 1, "key-1")
    second = submit(env, ref, 1, "key-1")

    assert first == second
    assert operations().count() == 1
    events = audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))
    assert [e.action for e in events].count("attempt.submit_accepted") == 1


# F-SUB-05, AC-009-14
def test_another_key_for_the_same_attempt_is_a_conflict():
    env = attempt_setup()
    ref = started(env)
    submit(env, ref, 1, "key-1")

    with pytest.raises(Conflict) as err:
        submit(env, ref, 1, "key-2")

    assert type(err.value) is Conflict
    assert operations().count() == 1


def test_the_same_key_with_another_draft_is_an_idempotency_mismatch():
    env = attempt_setup()
    ref = started(env)
    submit(env, ref, 1, "key-1")
    # возврат попытки в in_progress делает fail_submit; здесь он имитируется напрямую
    Attempt.objects.filter(uuid=ref.uuid).update(status="in_progress")
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 2", 1)

    with pytest.raises(IdempotencyMismatch):
        submit(env, ref, 2, "key-1")
