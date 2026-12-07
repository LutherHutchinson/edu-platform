from uuid import uuid4

import pytest
from course_support import enroll, make_offering, make_student, make_teacher
from people import guest

from modules.courses import queries
from modules.courses.exceptions import Forbidden, ValidationError
from modules.courses.models import Enrollment

pytestmark = pytest.mark.django_db


def test_student_gets_the_uuid_of_the_own_active_enrollment():
    offering = make_offering()
    student = enroll(offering, make_teacher(offering))

    found = queries.enrollment_of(student, student.user_uuid, offering.uuid)

    assert found == Enrollment.objects.get(user_id=student.user_uuid, offering__uuid=offering.uuid).uuid


def test_without_an_enrollment_the_answer_is_none():
    offering = make_offering()
    student = make_student()
    assert queries.enrollment_of(student, student.user_uuid, offering.uuid) is None


def test_enrollment_of_another_user_is_forbidden():
    offering = make_offering()
    teacher = make_teacher(offering)
    student, other = enroll(offering, teacher), enroll(offering, teacher)

    with pytest.raises(Forbidden):
        queries.enrollment_of(student, other.user_uuid, offering.uuid)
    with pytest.raises(Forbidden):
        queries.enrollment_of(guest(), student.user_uuid, offering.uuid)


@pytest.mark.parametrize("offering", ["x", None, 1])
def test_offering_must_be_a_uuid(offering):
    student = make_student()

    with pytest.raises(ValidationError):
        queries.enrollment_of(student, student.user_uuid, offering)


def test_unknown_offering_is_none():
    student = make_student()

    assert queries.enrollment_of(student, student.user_uuid, uuid4()) is None
