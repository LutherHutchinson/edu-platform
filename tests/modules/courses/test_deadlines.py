from datetime import timedelta
from uuid import uuid4

import pytest
from course_support import ADMIN, enroll, make_offering, make_student, make_teacher
from django.utils import timezone
from people import actor, guest

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands
from modules.courses.contracts import DeadlineScope
from modules.courses.exceptions import Forbidden, NotFound, ValidationError, VersionConflict
from modules.courses.models import Deadline

pytestmark = pytest.mark.django_db


def scope(offering, group=0, user=None):
    return DeadlineScope(offering.uuid, offering.group_uuids[group], user)


def set_dl(who, offering, assignment=None, due=None, cutoff=None, reason="плановый срок", number=None, **kw):
    due = due or timezone.now() + timedelta(days=7)
    return commands.set_deadline(
        who, kw.get("scope") or scope(offering), assignment or uuid4(), due, cutoff, reason, number
    )


def actions(ref):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef("deadline", ref.uuid))]


# F-DLN-01
def test_teacher_sets_group_deadline():
    offering = make_offering()
    teacher = make_teacher(offering)
    due, assignment = timezone.now() + timedelta(days=3), uuid4()

    ref = set_dl(teacher, offering, assignment, due)

    assert (ref.number, ref.scope, ref.assignment_uuid, ref.due_at, ref.cutoff_at) == (
        1,
        "group",
        assignment,
        due,
        None,
    )
    assert actions(ref) == ["deadline.set"]
    row = Deadline.objects.get()
    assert (row.group_id, row.enrollment_id, row.set_by_id) == (offering.group_uuids[0], None, teacher.user_uuid)


# F-DLN-02
def test_teacher_extends_one_student_only():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, other = enroll(offering, teacher), enroll(offering, teacher)
    assignment = uuid4()
    set_dl(teacher, offering, assignment)

    ref = set_dl(teacher, offering, assignment, scope=scope(offering, user=student.user_uuid))

    assert (ref.number, ref.scope) == (1, "student")
    assert Deadline.objects.filter(enrollment__user_id=student.user_uuid).count() == 1
    assert not Deadline.objects.filter(enrollment__user_id=other.user_uuid).exists()
    assert Deadline.objects.filter(group__isnull=False).count() == 1


# F-DLN-03
def test_foreign_offering_is_hidden_and_foreign_group_refused():
    offering = make_offering(count=2)

    with pytest.raises(NotFound):
        set_dl(make_teacher(make_offering()), offering)
    with pytest.raises(Forbidden):
        set_dl(make_teacher(offering, group=offering.group_uuids[1]), offering)

    assert not Deadline.objects.exists()


# F-DLN-04
@pytest.mark.parametrize("who", [make_student, lambda: actor("teacher", mfa=False), lambda: actor("admin"), guest])
def test_only_teacher_with_mfa_sets_deadline(who):
    offering = make_offering()

    with pytest.raises(Forbidden):
        set_dl(who(), offering)

    assert not Deadline.objects.exists()


# F-DLN-05
def test_invalid_dates_reason_and_scope_are_refused():
    offering = make_offering(count=2)
    teacher = make_teacher(offering)
    due = timezone.now() + timedelta(days=2)
    stranger = make_student()
    in_other_group = enroll(offering, teacher, group=1)

    for kw in (
        {"due": due, "cutoff": due - timedelta(seconds=1)},
        {"due": due.replace(tzinfo=None)},
        {"due": due, "cutoff": due.replace(tzinfo=None)},
        {"reason": " "},
        {"reason": "я" * 501},
        {"reason": None},
        {"scope": DeadlineScope(offering.uuid, uuid4(), None)},
        {"scope": DeadlineScope("abc", offering.group_uuids[0], None)},
        {"scope": DeadlineScope(offering.uuid, "abc", None)},
        {"scope": DeadlineScope(offering.uuid, offering.group_uuids[0], "abc")},
        {"scope": "group"},
    ):
        with pytest.raises(ValidationError):
            set_dl(teacher, offering, **kw)
    with pytest.raises(NotFound):
        set_dl(teacher, offering, scope=scope(offering, user=stranger.user_uuid))
    with pytest.raises(NotFound):
        set_dl(teacher, offering, scope=scope(offering, group=0, user=in_other_group.user_uuid))
    with pytest.raises(ValidationError):
        commands.set_deadline(teacher, scope(offering), "not-a-uuid", due, None, "причина", None)

    assert not Deadline.objects.exists()


def test_cutoff_equal_to_due_is_allowed():
    offering = make_offering()
    due = timezone.now() + timedelta(days=2)

    assert set_dl(make_teacher(offering), offering, due=due, cutoff=due).cutoff_at == due


# F-DLN-06
def test_next_version_keeps_the_previous_one():
    offering = make_offering()
    teacher = make_teacher(offering)
    assignment = uuid4()
    first = set_dl(teacher, offering, assignment)

    second = set_dl(teacher, offering, assignment, due=first.due_at + timedelta(days=1), number=1)

    assert (second.number, second.due_at) == (2, first.due_at + timedelta(days=1))
    assert sorted(Deadline.objects.values_list("number", flat=True)) == [1, 2]
    assert actions(second) == ["deadline.set"]


def test_versions_are_counted_per_assignment_and_per_scope():
    offering = make_offering(count=2)
    teacher = make_teacher(offering)

    first = set_dl(teacher, offering, uuid4())
    other_assignment = set_dl(teacher, offering, uuid4())
    other_group = set_dl(teacher, offering, uuid4(), scope=scope(offering, group=1))

    assert (first.number, other_assignment.number, other_group.number) == (1, 1, 1)


# F-DLN-07
@pytest.mark.parametrize("number", [None, 0, 2, "1", True, 1.0])
def test_wrong_expected_number_is_a_conflict(number):
    offering = make_offering()
    teacher = make_teacher(offering)
    assignment = uuid4()
    set_dl(teacher, offering, assignment)

    with pytest.raises(VersionConflict):
        set_dl(teacher, offering, assignment, number=number)

    assert Deadline.objects.count() == 1


def test_expected_number_on_a_new_deadline_is_a_conflict():
    offering = make_offering()

    with pytest.raises(VersionConflict):
        set_dl(make_teacher(offering), offering, number=1)

    assert not Deadline.objects.exists()


# F-DLN-09
def test_failed_audit_leaves_no_version(monkeypatch):
    offering = make_offering()
    teacher = make_teacher(offering)

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        set_dl(teacher, offering)

    assert not Deadline.objects.exists()


def test_personal_extension_in_a_foreign_group_is_forbidden():
    offering = make_offering(count=2)
    owner = make_teacher(offering, group=None)
    student = enroll(offering, owner, group=1)
    teacher = make_teacher(offering, group=offering.group_uuids[0])

    with pytest.raises(Forbidden):
        set_dl(teacher, offering, scope=scope(offering, group=1, user=student.user_uuid))

    assert not Deadline.objects.exists()


def test_audit_keeps_ids_dates_and_reason_for_group_and_personal_versions():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    due = timezone.now() + timedelta(days=4)

    group = set_dl(teacher, offering, assignment, due, reason="общий срок")
    personal = set_dl(
        teacher,
        offering,
        assignment,
        due,
        due + timedelta(days=1),
        "больничный",
        scope=scope(offering, user=student.user_uuid),
    )

    events = {r.uuid: r for r in (audit.events_for(ADMIN, ObjectRef("deadline", d.uuid))[0] for d in (group, personal))}
    g, p = events[group.uuid], events[personal.uuid]
    assert (g.reason, g.data["scope"], g.data["cutoff_at"], "user_uuid" in g.data) == (
        "общий срок",
        "group",
        None,
        False,
    )
    assert (p.reason, p.data["scope"], p.data["user_uuid"]) == ("больничный", "student", str(student.user_uuid))
    assert p.data["cutoff_at"] == (due + timedelta(days=1)).isoformat()
    assert p.data["assignment_uuid"] == str(assignment) and p.data["number"] == 1
