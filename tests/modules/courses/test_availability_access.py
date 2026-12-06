from datetime import timedelta
from uuid import uuid4

import pytest
from course_support import interval, make_invite, make_offering, make_student, make_teacher
from django.utils import timezone
from people import guest

from modules.academic_structure.models import GroupMembership
from modules.courses import commands, queries
from modules.courses.contracts import Target
from modules.courses.exceptions import Forbidden, NotFound, ValidationError
from modules.courses.models import Enrollment

pytestmark = pytest.mark.django_db


def enrolled(offering, teacher, group=0):
    student = make_student()
    invite = make_invite(offering, teacher, group=group)
    request = commands.request_join(student, invite.code)
    commands.approve_join(teacher, [request.uuid])
    return student


def open_for(teacher, offering, group=0, window=None, target=None):
    target = target or Target("resource", uuid4())
    opens, closes = window or interval(start=-1, hours=2)
    commands.set_availability(teacher, offering.uuid, offering.group_uuids[group], target, opens, closes, None)
    return target


def check(student, offering, target, at=None):
    return queries.check_access(student, student.user_uuid, offering.uuid, target, at or timezone.now())


# F-AVL-09
def test_enrolled_student_reaches_open_target():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, target = enrolled(offering, teacher), open_for(teacher, offering)

    assert check(student, offering, target) is None


# F-AVL-10, AC-001-09
def test_student_without_enrollment_gets_not_found():
    offering = make_offering()
    teacher = make_teacher(offering)
    target = open_for(teacher, offering)

    with pytest.raises(NotFound):
        check(make_student(), offering, target)


# F-AVL-11, AC-001-05
@pytest.mark.parametrize("decision", ["pending", "rejected"])
def test_undecided_request_gives_not_found(decision):
    offering = make_offering()
    teacher = make_teacher(offering)
    target = open_for(teacher, offering)
    student = make_student()
    request = commands.request_join(student, make_invite(offering, teacher).code)
    if decision == "rejected":
        commands.reject_join(teacher, request.uuid)

    with pytest.raises(NotFound):
        check(student, offering, target)


# F-AVL-12
@pytest.mark.parametrize("start", [-3, 2])
def test_target_outside_window_is_closed(start):
    offering = make_offering()
    teacher = make_teacher(offering)
    student = enrolled(offering, teacher)
    target = open_for(teacher, offering, window=interval(start=start, hours=1))

    with pytest.raises(NotFound):
        check(student, offering, target)


def test_target_without_rule_is_closed():
    offering = make_offering()
    student = enrolled(offering, make_teacher(offering))

    with pytest.raises(NotFound):
        check(student, offering, Target("resource", uuid4()))


# F-AVL-13
def test_window_is_closed_on_the_right_edge():
    offering = make_offering()
    teacher = make_teacher(offering)
    student = enrolled(offering, teacher)
    opens, closes = interval(start=1, hours=1)
    target = open_for(teacher, offering, window=(opens, closes))

    assert check(student, offering, target, at=opens) is None
    assert check(student, offering, target, at=closes - timedelta(microseconds=1)) is None
    with pytest.raises(NotFound):
        check(student, offering, target, at=opens - timedelta(microseconds=1))
    with pytest.raises(NotFound):
        check(student, offering, target, at=closes)


# F-AVL-14
def test_target_open_for_other_group_is_closed():
    offering = make_offering(count=2)
    teacher = make_teacher(offering)
    student = enrolled(offering, teacher, group=1)
    target = open_for(teacher, offering, group=0)

    with pytest.raises(NotFound):
        check(student, offering, target)


def test_other_offering_and_withdrawn_student_get_not_found():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, target = enrolled(offering, teacher), open_for(teacher, offering)

    with pytest.raises(NotFound):
        check(student, make_offering(), target)
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")
    with pytest.raises(NotFound):
        check(student, offering, target)


# F-AVL-16
def test_only_the_student_himself_is_checked():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, target = enrolled(offering, teacher), open_for(teacher, offering)
    now = timezone.now()

    with pytest.raises(Forbidden):
        queries.check_access(make_student(), student.user_uuid, offering.uuid, target, now)
    with pytest.raises(Forbidden):
        queries.check_access(guest(), student.user_uuid, offering.uuid, target, now)
    with pytest.raises(ValidationError):
        queries.check_access(student, student.user_uuid, offering.uuid, target, now.replace(tzinfo=None))


@pytest.mark.parametrize("target", [None, "resource", Target("resource", "not-a-uuid")])
@pytest.mark.parametrize("at", [None, "2026-12-06"])
def test_malformed_arguments_are_validation_errors(target, at):
    offering = make_offering()
    student = enrolled(offering, make_teacher(offering))

    with pytest.raises(ValidationError):
        queries.check_access(student, student.user_uuid, offering.uuid, target, at)


def test_student_who_left_the_group_gets_not_found():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, target = enrolled(offering, teacher), open_for(teacher, offering)
    GroupMembership.objects.filter(user_id=student.user_uuid).update(ended_at=timezone.now())

    with pytest.raises(NotFound):
        check(student, offering, target)


def test_rule_of_another_offering_does_not_open_this_one():
    first, second = make_offering(), make_offering()
    teacher = make_teacher(first)
    student = enrolled(first, teacher)
    target = open_for(make_teacher(second), second)

    with pytest.raises(NotFound):
        check(student, first, target)


def test_guest_with_empty_user_is_forbidden():
    offering = make_offering()

    with pytest.raises(Forbidden):
        queries.check_access(guest(), None, offering.uuid, Target("resource", uuid4()), timezone.now())
