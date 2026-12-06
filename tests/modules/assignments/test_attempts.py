from uuid import uuid4

import pytest
from assignment_support import attempt_setup, new_assignment, open_assignment, publish
from course_support import ADMIN, enroll, interval, make_invite, make_student
from env_support import make_template
from people import actor, guest, make_user

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.assignments import commands
from modules.assignments.exceptions import (
    AttemptsExhausted,
    Closed,
    Conflict,
    Forbidden,
    NotFound,
    ValidationError,
    VersionConflict,
)
from modules.assignments.models import Attempt, AttemptAnswer
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.environments import queries as environments

pytestmark = pytest.mark.django_db


def start(env, who=None, assignment=None):
    return commands.start_attempt(who or env.student, env.offering.uuid, (assignment or env.assignment).uuid)


def save(who, attempt, slot="main", content="SELECT 1", revision=None):
    return commands.save_answer(who, attempt.uuid, slot, content, revision)


def close_rule(env, assignment=None):
    opens, closes = interval(start=-3, hours=1)
    target = Target("assignment", (assignment or env.assignment).uuid)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, opens, closes, 1)


def mark_submitted(attempt):
    Attempt.objects.filter(uuid=attempt.uuid).update(status="submitted")


# F-ASG-14
def test_student_starts_first_attempt_with_environment_from_the_version_template():
    env = attempt_setup()

    ref = start(env)

    assert (ref.number, ref.status, ref.assignment_uuid, ref.version) == (1, "in_progress", env.assignment.uuid, 1)
    state = environments.get(env.student, ref.environment_uuid)
    assert (state.kind, state.status, state.engine, state.engine_version) == (
        "practice",
        "provisioning",
        "postgresql",
        "18",
    )
    events = audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))
    assert [e.action for e in events] == ["attempt.started"]


# F-ASG-16
def test_assignments_of_one_series_share_the_environment():
    env = attempt_setup()
    series = commands.create_series(env.author, env.course.uuid, "Серия")
    first = new_assignment(env.author, env.course, series.uuid, 1)
    second = new_assignment(env.author, env.course, series.uuid, 2)
    publish(env.author, first)
    publish(env.author, second, make_template())
    for assignment in (first, second):
        open_assignment(env.teacher, env.offering, assignment)

    one, two = start(env, assignment=first), start(env, assignment=second)

    assert one.environment_uuid == two.environment_uuid
    assert start(env).environment_uuid != one.environment_uuid


# F-ASG-17
def test_repeated_start_returns_the_unfinished_attempt():
    env = attempt_setup()

    first = start(env)

    assert start(env) == first
    assert Attempt.objects.count() == 1


# F-ASG-18
def test_every_refusal_without_access_looks_the_same():
    env = attempt_setup(count=2)
    other_group = enroll(env.offering, env.teacher, group=1)
    pending = make_student()
    courses.request_join(pending, make_invite(env.offering, env.teacher).code)
    no_rule = new_assignment(env.author, env.course)
    publish(env.author, no_rule)
    cases = [
        (make_student(), env.assignment),
        (other_group, env.assignment),
        (pending, env.assignment),
        (env.student, no_rule),
    ]
    seen = set()

    for who, assignment in cases:
        with pytest.raises(NotFound) as err:
            start(env, who, assignment)
        seen.add((type(err.value), str(err.value)))

    assert len(seen) == 1
    assert not Attempt.objects.exists()


# F-ASG-19
def test_foreign_unknown_and_unpublished_assignments_are_not_found():
    env = attempt_setup()
    foreign = new_assignment()
    publish(env.author, foreign)
    open_assignment(env.teacher, env.offering, foreign)
    draft = new_assignment(env.author, env.course)
    open_assignment(env.teacher, env.offering, draft)

    class Ref:
        uuid = uuid4()

    for assignment in (foreign, draft, Ref):
        with pytest.raises(NotFound):
            start(env, assignment=assignment)


def test_guest_teacher_and_malformed_ids():
    env = attempt_setup()

    with pytest.raises(Forbidden):
        start(env, guest())
    with pytest.raises(NotFound):
        start(env, env.teacher)
    for offering, assignment in (("x", env.assignment.uuid), (env.offering.uuid, None)):
        with pytest.raises(ValidationError):
            commands.start_attempt(env.student, offering, assignment)


# F-ASG-20
def test_attempts_are_limited_by_the_version():
    env = attempt_setup(max_attempts=2)
    first = start(env)

    mark_submitted(first)
    second = start(env)
    assert (second.number, second.uuid != first.uuid) == (2, True)

    mark_submitted(second)
    with pytest.raises(AttemptsExhausted):
        start(env)
    assert Attempt.objects.count() == 2


def test_submitting_attempt_is_returned_as_unfinished():
    env = attempt_setup()
    attempt = start(env)
    Attempt.objects.filter(uuid=attempt.uuid).update(status="submitting")

    assert start(env).uuid == attempt.uuid


# F-ASG-21
def test_save_answer_walks_revisions():
    env = attempt_setup()
    attempt = start(env)

    one = save(env.student, attempt, content="SELECT 1")
    two = save(env.student, attempt, content="SELECT 2", revision=1)

    assert (one.revision, two.revision, two.slot) == (1, 2, "main")
    row = AttemptAnswer.objects.get()
    assert (row.content, row.revision) == ("SELECT 2", 2)


def test_slots_are_independent():
    env = attempt_setup()
    attempt = start(env)

    save(env.student, attempt, "a")
    save(env.student, attempt, "b")
    save(env.student, attempt, "a", revision=1)

    assert dict(AttemptAnswer.objects.values_list("slot", "revision")) == {"a": 2, "b": 1}


# F-ASG-22
def test_stale_or_misplaced_revision_is_a_version_conflict():
    env = attempt_setup()
    attempt = start(env)
    save(env.student, attempt)
    save(env.student, attempt, revision=1)

    for revision in (1, 3, None):
        with pytest.raises(VersionConflict):
            save(env.student, attempt, revision=revision)
    with pytest.raises(VersionConflict):
        save(env.student, attempt, "other", revision=1)

    assert AttemptAnswer.objects.get(slot="main").revision == 2


@pytest.mark.parametrize(
    ("slot", "text", "revision"),
    [
        ("", "x", None),
        ("a b", "x", None),
        ("a_b", "x", None),
        ("a" * 65, "x", None),
        (None, "x", None),
        ("main", None, None),
        ("main", b"x", None),
        ("main", "a\x00b", None),
        ("main", "a\ud800b", None),
        ("main", "x" * (1024 * 1024 + 1), None),
        ("main", "я" * (512 * 1024 + 1), None),
        ("main", "x", 0),
        ("main", "x", True),
        ("main", "x", "1"),
    ],
)
def test_invalid_answers_are_rejected(slot, text, revision):
    env = attempt_setup()
    attempt = start(env)

    with pytest.raises(ValidationError):
        commands.save_answer(env.student, attempt.uuid, slot, text, revision)

    assert not AttemptAnswer.objects.exists()


def test_answer_of_exactly_one_megabyte_and_empty_text_are_accepted():
    env = attempt_setup()
    attempt = start(env)

    assert save(env.student, attempt, "big", "x" * 1024 * 1024).revision == 1
    assert save(env.student, attempt, "empty", "").revision == 1


def test_attempt_holds_at_most_fifty_slots():
    env = attempt_setup()
    attempt = start(env)
    for i in range(50):
        save(env.student, attempt, f"s{i}")

    with pytest.raises(ValidationError):
        save(env.student, attempt, "s50")
    assert save(env.student, attempt, "s0", revision=1).revision == 2


# F-ASG-24
def test_closed_assignment_refuses_writes_but_keeps_the_draft():
    env = attempt_setup(max_attempts=3)
    attempt = start(env)
    save(env.student, attempt, content="draft")
    close_rule(env)

    with pytest.raises(Closed):
        save(env.student, attempt, content="late", revision=1)
    mark_submitted(attempt)
    with pytest.raises(Closed):
        start(env)

    assert AttemptAnswer.objects.get().content == "draft"
    assert Closed.code == "closed"


def test_closed_assignment_without_attempt_is_plain_not_found():
    env = attempt_setup()
    close_rule(env)

    with pytest.raises(NotFound):
        start(env)


def test_unfinished_attempt_is_still_returned_after_closing():
    env = attempt_setup()
    attempt = start(env)
    close_rule(env)

    assert start(env) == attempt


# F-ASG-25
def test_draft_survives_transfer_and_follows_the_new_group_rules():
    env = attempt_setup(count=2)
    attempt = start(env)
    save(env.student, attempt, content="draft")
    officer = actor("transfer_officer", user=make_user().uuid)
    current = academic.current_membership(officer, env.student.user_uuid)
    groups.transfer(officer, env.student.user_uuid, env.offering.group_uuids[1], "перевод", current.version)

    with pytest.raises(Closed):
        save(env.student, attempt, content="x", revision=1)
    assert AttemptAnswer.objects.get().content == "draft"

    open_assignment(env.teacher, env.offering, env.assignment, group=1)
    assert save(env.student, attempt, content="y", revision=1).revision == 2


# F-ASG-26
def test_foreign_unknown_and_submitted_attempts():
    env = attempt_setup()
    attempt = start(env)
    stranger = enroll(env.offering, env.teacher)

    class Ref:
        uuid = uuid4()

    for who, ref in ((stranger, attempt), (env.student, Ref), (env.teacher, attempt)):
        with pytest.raises(NotFound):
            save(who, ref)
    with pytest.raises(Forbidden):
        save(guest(), attempt)

    mark_submitted(attempt)
    with pytest.raises(Conflict) as err:
        save(env.student, attempt)
    assert not isinstance(err.value, (VersionConflict, Closed))
    assert not AttemptAnswer.objects.exists()


def test_audit_never_holds_answers(monkeypatch):
    env = attempt_setup()
    attempt = start(env)
    seen = []
    monkeypatch.setattr(commands.audit, "record", lambda *a, **k: seen.append(a))

    save(env.student, attempt, content="SECRET-ANSWER")

    assert seen == []


def test_failed_audit_leaves_no_attempt(monkeypatch):
    env = attempt_setup()

    def boom(*_a, **_k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(commands.audit, "record", boom)
    with pytest.raises(RuntimeError):
        start(env)

    assert not Attempt.objects.exists()


def test_series_environment_must_match_the_engine_of_the_version():
    env = attempt_setup()
    series = commands.create_series(env.author, env.course.uuid, "Серия")
    first = new_assignment(env.author, env.course, series.uuid, 1)
    second = new_assignment(env.author, env.course, series.uuid, 2)
    publish(env.author, first)
    publish(env.author, second, make_template(version="17"))
    for assignment in (first, second):
        open_assignment(env.teacher, env.offering, assignment)
    start(env, assignment=first)

    with pytest.raises(Conflict):
        start(env, assignment=second)

    assert Attempt.objects.count() == 1


def test_guest_gets_forbidden_before_input_validation():
    env = attempt_setup()
    attempt = start(env)

    with pytest.raises(Forbidden):
        commands.save_answer(guest(), attempt.uuid, "bad slot", "x", None)
