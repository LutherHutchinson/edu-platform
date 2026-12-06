from uuid import uuid4

import pytest
from assignment_support import make_course
from course_support import enroll, make_offering, make_student, make_teacher
from django.utils import timezone
from people import guest

from modules.courses import commands, queries
from modules.courses.contracts import Target
from modules.courses.exceptions import Forbidden, NotFound, ValidationError

pytestmark = pytest.mark.django_db


def test_student_and_teacher_of_the_offering_get_the_course():
    course = make_course()
    offering = make_offering(course=course)
    teacher = make_teacher(offering)

    assert queries.course_of(teacher, offering.uuid) == course.uuid
    assert queries.course_of(enroll(offering, teacher), offering.uuid) == course.uuid


@pytest.mark.parametrize("who", [make_student, lambda: make_teacher(make_offering())])
def test_outsiders_and_unknown_offering_get_the_same_not_found(who):
    offering = make_offering()
    messages = set()

    for target in (offering.uuid, uuid4()):
        with pytest.raises(NotFound) as err:
            queries.course_of(who(), target)
        messages.add(str(err.value))

    assert len(messages) == 1


def test_guest_is_forbidden():
    with pytest.raises(Forbidden):
        queries.course_of(guest(), make_offering().uuid)


def test_assignment_is_a_known_access_target():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, target = enroll(offering, teacher), Target("assignment", uuid4())
    opens = timezone.now() - timezone.timedelta(hours=1)

    commands.set_availability(
        teacher, offering.uuid, offering.group_uuids[0], target, opens, opens + timezone.timedelta(hours=2), None
    )

    assert queries.check_access(student, student.user_uuid, offering.uuid, target, timezone.now()) is None


def test_malformed_offering_is_a_validation_error():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))
    target = Target("resource", uuid4())

    for bad in ("x", None, 5):
        with pytest.raises(ValidationError):
            queries.course_of(student, bad)
        with pytest.raises(ValidationError):
            queries.check_access(student, student.user_uuid, bad, target, timezone.now())
