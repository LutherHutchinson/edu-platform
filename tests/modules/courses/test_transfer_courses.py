import pytest
from course_support import make_invite, make_offering, make_student, make_teacher
from people import actor, make_user

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.courses import commands, queries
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
