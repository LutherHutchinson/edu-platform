import pytest
from course_support import make_invite, make_offering, make_student, make_teacher
from people import actor, guest, make_user

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.courses import commands, queries
from modules.courses.exceptions import Forbidden

pytestmark = pytest.mark.django_db


def enroll(offering, teacher, group=0):
    student = make_student()
    request = commands.request_join(student, make_invite(offering, teacher, group=group).code)
    commands.approve_join(teacher, [request.uuid])
    return student


def test_teacher_of_whole_offering_teaches_its_students():
    offering = make_offering(count=2)
    teacher = make_teacher(offering)

    assert queries.teaches(teacher, enroll(offering, teacher, group=1).user_uuid) is True


def test_group_teacher_teaches_only_current_group():
    offering = make_offering(count=2)
    owner = make_teacher(offering)
    first = make_teacher(offering, group=offering.group_uuids[0])
    second = make_teacher(offering, group=offering.group_uuids[1])
    student = enroll(offering, owner, group=0)

    assert queries.teaches(first, student.user_uuid) is True
    assert queries.teaches(second, student.user_uuid) is False


def test_stranger_unknown_and_other_offering_are_not_taught():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))

    assert queries.teaches(make_teacher(make_offering()), student.user_uuid) is False
    assert queries.teaches(make_teacher(offering), make_user().uuid) is False


def test_withdrawn_student_is_not_taught():
    from modules.courses.models import Enrollment

    offering = make_offering()
    teacher = make_teacher(offering)
    student = enroll(offering, teacher)
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")

    assert queries.teaches(teacher, student.user_uuid) is False


# F-RST-12
def test_area_follows_the_current_group():
    offering = make_offering(count=2)
    owner = make_teacher(offering)
    first = make_teacher(offering, group=offering.group_uuids[0])
    student = enroll(offering, owner, group=0)
    officer = actor("transfer_officer", user=make_user().uuid)
    current = academic.current_membership(officer, student.user_uuid)

    moved = groups.transfer(officer, student.user_uuid, offering.group_uuids[1], "причина", current.version)
    assert queries.teaches(first, student.user_uuid) is False
    groups.transfer(officer, student.user_uuid, offering.group_uuids[0], "причина", moved.version)

    assert queries.teaches(first, student.user_uuid) is True


@pytest.mark.parametrize("who", [actor(), actor("content"), actor("teacher", mfa=False), guest()])
def test_only_teacher_with_mfa_asks(who):
    with pytest.raises(Forbidden):
        queries.teaches(who, make_user().uuid)


def test_area_can_be_narrowed_to_one_offering():
    first = make_offering()
    second = make_offering(group_ids=list(first.group_uuids))
    teacher = make_teacher(first)
    other_teacher = make_teacher(second)
    student = enroll(first, teacher)
    request = commands.request_join(student, make_invite(second, other_teacher).code)
    commands.approve_join(other_teacher, [request.uuid])

    assert queries.teaches(other_teacher, student.user_uuid) is True
    assert queries.teaches(other_teacher, student.user_uuid, first.uuid) is False
    assert queries.teaches(other_teacher, student.user_uuid, second.uuid) is True
