from uuid import uuid4

import pytest
from course_support import interval, make_invite, make_offering, make_student, make_teacher
from django.utils import timezone
from people import actor, make_user

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.courses import commands, queries
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.courses.models import Enrollment, JoinRequest

pytestmark = pytest.mark.django_db


# F-TRF-11
def test_transfer_keeps_enrollments_and_requests():
    officer = actor("transfer_officer", user=make_user().uuid)
    offering = make_offering()
    teacher, student = make_teacher(offering), make_student()
    request = commands.request_join(student, make_invite(offering, teacher).code)
    commands.approve_join(teacher, [request.uuid])
    other = groups.create_group(actor("admin"), "TRC-1", "Группа", 2026)
    current = academic.current_membership(officer, student.user_uuid)
    enrollments = list(Enrollment.objects.values_list("uuid", "status"))
    requests = list(JoinRequest.objects.values_list("uuid", "status"))

    groups.transfer(officer, student.user_uuid, other.uuid, "причина", current.version)

    assert list(Enrollment.objects.values_list("uuid", "status")) == enrollments
    assert list(JoinRequest.objects.values_list("uuid", "status")) == requests
    assert [r.status for r in queries.my_requests(student)] == ["approved"]


# F-TRF-12
def test_access_follows_the_new_group():
    offering = make_offering(count=2)
    teacher, student = make_teacher(offering), make_student()
    request = commands.request_join(student, make_invite(offering, teacher).code)
    commands.approve_join(teacher, [request.uuid])
    officer = actor("transfer_officer", user=make_user().uuid)
    target = Target("resource", uuid4())
    opens, closes = interval(start=-1, hours=2)
    first, second = offering.group_uuids
    now = timezone.now()

    commands.set_availability(teacher, offering.uuid, first, target, opens, closes, None)
    assert queries.check_access(student, student.user_uuid, offering.uuid, target, now) is None
    current = academic.current_membership(officer, student.user_uuid)
    groups.transfer(officer, student.user_uuid, second, "причина", current.version)

    with pytest.raises(NotFound):
        queries.check_access(student, student.user_uuid, offering.uuid, target, now)
    commands.set_availability(teacher, offering.uuid, second, target, opens, closes, None)
    assert queries.check_access(student, student.user_uuid, offering.uuid, target, now) is None
