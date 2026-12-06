from datetime import timedelta
from uuid import uuid4

import pytest
from course_support import enroll, make_offering, make_student, make_teacher
from django.utils import timezone
from people import actor, guest, make_user

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.courses import commands, queries
from modules.courses.contracts import DeadlineScope
from modules.courses.exceptions import Forbidden, ValidationError
from modules.courses.models import Enrollment

pytestmark = pytest.mark.django_db


def put(teacher, offering, assignment, days, group=0, user=None, number=None):
    due = timezone.now() + timedelta(days=days)
    scope = DeadlineScope(offering.uuid, offering.group_uuids[group], user)
    return commands.set_deadline(teacher, scope, assignment, due, None, "срок", number)


def effective(student, offering, assignment):
    return queries.effective_deadline(student, student.user_uuid, offering.uuid, assignment)


# F-DLN-10
def test_group_deadline_applies_to_a_student_of_the_group():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    group = put(teacher, offering, assignment, 5)

    ref = effective(student, offering, assignment)

    assert (ref.uuid, ref.number, ref.scope, ref.due_at) == (group.uuid, 1, "group", group.due_at)


def test_latest_group_version_wins_and_other_assignment_is_not_mixed():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    put(teacher, offering, assignment, 5)
    second = put(teacher, offering, assignment, 9, number=1)
    put(teacher, offering, uuid4(), 1)

    assert effective(student, offering, assignment).uuid == second.uuid


# F-DLN-11
def test_personal_extension_beats_group_for_that_student_only():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, other, assignment = enroll(offering, teacher), enroll(offering, teacher), uuid4()
    group = put(teacher, offering, assignment, 5)
    personal = put(teacher, offering, assignment, 8, user=student.user_uuid)

    mine, theirs = effective(student, offering, assignment), effective(other, offering, assignment)

    assert (mine.uuid, mine.scope, mine.due_at) == (personal.uuid, "student", personal.due_at)
    assert theirs.uuid == group.uuid


def test_latest_personal_version_wins_even_if_earlier_than_group():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    put(teacher, offering, assignment, 5)
    put(teacher, offering, assignment, 8, user=student.user_uuid)
    latest = put(teacher, offering, assignment, 2, user=student.user_uuid, number=1)

    assert effective(student, offering, assignment).uuid == latest.uuid


# F-DLN-12
def test_no_deadline_gives_none():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))

    assert effective(student, offering, uuid4()) is None


# F-DLN-13
def test_transfer_switches_to_the_new_group_deadline_and_keeps_personal():
    offering = make_offering(count=2)
    teacher = make_teacher(offering, group=None)
    student, assignment = enroll(offering, teacher, group=0), uuid4()
    put(teacher, offering, assignment, 5, group=0)
    new_group = put(teacher, offering, assignment, 12, group=1)
    officer = actor("transfer_officer", user=make_user().uuid)
    current = academic.current_membership(officer, student.user_uuid)

    groups.transfer(officer, student.user_uuid, offering.group_uuids[1], "перевод", current.version)

    assert effective(student, offering, assignment).uuid == new_group.uuid


def test_personal_extension_survives_a_transfer():
    offering = make_offering(count=2)
    teacher = make_teacher(offering, group=None)
    student, assignment = enroll(offering, teacher, group=0), uuid4()
    personal = put(teacher, offering, assignment, 8, group=0, user=student.user_uuid)
    put(teacher, offering, assignment, 12, group=1)
    officer = actor("transfer_officer", user=make_user().uuid)
    current = academic.current_membership(officer, student.user_uuid)

    groups.transfer(officer, student.user_uuid, offering.group_uuids[1], "перевод", current.version)

    assert effective(student, offering, assignment).uuid == personal.uuid


# F-DLN-14
def test_only_the_student_asks_and_not_enrolled_gets_none():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    put(teacher, offering, assignment, 5)

    for who in (make_student(), teacher, guest()):
        with pytest.raises(Forbidden):
            queries.effective_deadline(who, student.user_uuid, offering.uuid, assignment)
    assert effective(make_student(), offering, assignment) is None
    assert queries.effective_deadline(student, student.user_uuid, uuid4(), assignment) is None


def test_withdrawn_student_gets_none():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    put(teacher, offering, assignment, 5)
    Enrollment.objects.update(status="withdrawn")

    assert effective(student, offering, assignment) is None


def test_assignment_must_be_a_uuid():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))

    with pytest.raises(ValidationError):
        effective(student, offering, "not-a-uuid")


def test_student_without_group_membership_gets_only_a_personal_deadline():
    from modules.academic_structure.models import GroupMembership

    offering = make_offering()
    teacher = make_teacher(offering)
    student, assignment = enroll(offering, teacher), uuid4()
    personal = put(teacher, offering, assignment, 8, user=student.user_uuid)
    put(teacher, offering, uuid4(), 3)
    GroupMembership.objects.update(ended_at=timezone.now())

    assert effective(student, offering, assignment).uuid == personal.uuid
    assert effective(student, offering, uuid4()) is None


def test_new_group_without_its_own_deadline_gives_none_after_transfer():
    offering = make_offering(count=2)
    teacher = make_teacher(offering, group=None)
    student, assignment = enroll(offering, teacher, group=0), uuid4()
    put(teacher, offering, assignment, 5, group=0)
    officer = actor("transfer_officer", user=make_user().uuid)
    current = academic.current_membership(officer, student.user_uuid)

    groups.transfer(officer, student.user_uuid, offering.group_uuids[1], "перевод", current.version)

    assert effective(student, offering, assignment) is None


def test_offering_must_be_a_uuid():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))

    with pytest.raises(ValidationError):
        queries.effective_deadline(student, student.user_uuid, "abc", uuid4())
