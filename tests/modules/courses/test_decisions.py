from uuid import uuid4

import pytest
from course_support import ADMIN, make_invite, make_offering, make_student, make_teacher
from people import actor, guest

from modules.academic_structure import queries as academic
from modules.academic_structure.models import GroupMembership
from modules.audit import commands as audit_commands
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands, queries
from modules.courses.exceptions import Conflict, Forbidden, NotFound, Unauthenticated
from modules.courses.models import CourseOffering, Enrollment, JoinRequest

pytestmark = pytest.mark.django_db


def actions(uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef("join_request", uuid))]


def apply(offering=None, teacher=None, student=None, group=0):
    offering = offering or make_offering()
    teacher = teacher or make_teacher(offering)
    student = student or make_student()
    invite = make_invite(offering, teacher, group=group)
    return commands.request_join(student, invite.code), teacher, student


def status(request):
    return JoinRequest.objects.get(uuid=request.uuid).status


# AC-001-02
def test_approval_enrolls_and_adds_to_group():
    offering = make_offering()
    teacher = make_teacher(offering)
    first, _, one = apply(offering, teacher)
    second, _, two = apply(offering, teacher)

    decisions = commands.approve_join(teacher, [first.uuid, second.uuid])

    assert [(d.request_uuid, d.error) for d in decisions] == [(first.uuid, None), (second.uuid, None)]
    assert {e.user_id for e in Enrollment.objects.filter(status="active")} == {one.user_uuid, two.user_uuid}
    assert academic.current_group(one, one.user_uuid).uuid == first.group_uuid
    row = JoinRequest.objects.get(uuid=first.uuid)
    assert (row.status, row.decided_by_id) == ("approved", teacher.user_uuid)
    assert row.decided_at is not None
    assert actions(first.uuid) == ["join.requested", "join.approved"]


# AC-001-18
def test_rejection_leaves_no_enrollment():
    request, teacher, _ = apply()

    assert commands.reject_join(teacher, request.uuid).status == "rejected"

    assert not Enrollment.objects.exists()
    assert not GroupMembership.objects.exists()
    assert actions(request.uuid) == ["join.requested", "join.rejected"]


@pytest.mark.parametrize("first", ["approve", "reject"])
def test_decided_request_is_not_decided_again(first):
    request, teacher, _ = apply()
    if first == "approve":
        commands.approve_join(teacher, [request.uuid])
    else:
        commands.reject_join(teacher, request.uuid)
    before = status(request)

    assert commands.approve_join(teacher, [request.uuid])[0].error == "conflict"
    with pytest.raises(Conflict):
        commands.reject_join(teacher, request.uuid)
    assert status(request) == before


# AC-001-19, AC-001-10
@pytest.mark.parametrize("who", [make_student, lambda: actor("admin"), lambda: actor("teacher", mfa=False), guest])
def test_only_teacher_with_mfa_decides(who):
    request, _, _ = apply()
    stranger = who()

    with pytest.raises(Forbidden):
        commands.approve_join(stranger, [request.uuid])
    with pytest.raises(Forbidden):
        commands.reject_join(stranger, request.uuid)

    assert status(request) == "pending"


@pytest.mark.parametrize("neighbour", [True, False])
def test_other_area_does_not_see_request(neighbour):
    offering = make_offering(2)
    request, _, _ = apply(offering, group=0)
    stranger = make_teacher(offering, offering.group_uuids[1]) if neighbour else make_teacher(make_offering())

    unknown = uuid4()

    decisions = commands.approve_join(stranger, [request.uuid, unknown])

    assert [(d.request_uuid, d.error) for d in decisions] == [(request.uuid, "not_found"), (unknown, "not_found")]
    with pytest.raises(NotFound):
        commands.reject_join(stranger, request.uuid)

    assert status(request) == "pending"


# F-ENR-08
def test_other_group_is_refused_without_stopping_batch():
    offering, other = make_offering(), make_offering()
    teacher = make_teacher(offering)
    first, _, student = apply(offering, teacher)
    commands.approve_join(teacher, [first.uuid])
    second_teacher = make_teacher(other)
    moved, _, _ = apply(other, second_teacher, student)
    fresh, _, _ = apply(other, second_teacher)

    decisions = commands.approve_join(second_teacher, [moved.uuid, fresh.uuid])

    assert [d.error for d in decisions] == ["conflict", None]
    assert (status(moved), status(fresh)) == ("pending", "approved")
    assert Enrollment.objects.filter(user_id=student.user_uuid).count() == 1


# F-ENR-09
def test_second_course_keeps_membership():
    offering = make_offering()
    teacher = make_teacher(offering)
    first, _, student = apply(offering, teacher)
    commands.approve_join(teacher, [first.uuid])
    second_offering = commands.create_offering(
        ADMIN,
        CourseOffering.objects.get(uuid=offering.uuid).release.uuid,
        "Второй",
        offering.starts_on,
        offering.ends_on,
        offering.group_uuids,
    )
    second, second_teacher, _ = apply(second_offering, student=student)

    assert commands.approve_join(second_teacher, [second.uuid])[0].error is None

    assert Enrollment.objects.filter(user_id=student.user_uuid).count() == 2
    assert GroupMembership.objects.filter(user_id=student.user_uuid).count() == 1


# F-ENR-10
def test_failed_audit_leaves_request_pending(monkeypatch):
    request, teacher, _ = apply()
    record = audit_commands.record

    def broken(actor, action, *args):
        if action == "join.approved":
            raise RuntimeError("audit is down")
        return record(actor, action, *args)

    monkeypatch.setattr(audit_commands, "record", broken)

    with pytest.raises(RuntimeError):
        commands.approve_join(teacher, [request.uuid])

    assert status(request) == "pending"
    assert not Enrollment.objects.exists()
    assert not GroupMembership.objects.exists()


# F-ENR-14
def test_closed_offering_takes_no_approval():
    request, teacher, _ = apply()
    CourseOffering.objects.filter(uuid=request.offering_uuid).update(status="closed")

    assert commands.approve_join(teacher, [request.uuid])[0].error == "conflict"
    assert status(request) == "pending"


def test_teacher_sees_own_area():
    offering = make_offering(2)
    near = make_teacher(offering, offering.group_uuids[0])
    whole = make_teacher(offering)
    first, _, student = apply(offering, whole, group=0)
    second, _, _ = apply(offering, whole, group=1)
    apply()

    (mine,) = queries.teaching_offerings(near)
    assert (mine.uuid, [g.uuid for g in mine.groups]) == (offering.uuid, [offering.group_uuids[0]])
    assert len(queries.teaching_offerings(whole)[0].groups) == 2

    # F-ENR-12
    (seen,) = queries.pending_requests(near, offering.uuid)
    assert (seen.uuid, seen.user_uuid, seen.full_name) == (first.uuid, student.user_uuid, "Тестовый Пользователь")
    assert "@" in seen.email
    assert {r.uuid for r in queries.pending_requests(whole, offering.uuid)} == {first.uuid, second.uuid}
    assert {i.group_uuid for i in queries.offering_invites(near, offering.uuid)} == {offering.group_uuids[0]}
    assert len(queries.offering_invites(whole, offering.uuid)) == 2


@pytest.mark.parametrize("query", [queries.pending_requests, queries.offering_invites])
def test_foreign_offering_is_not_listed(query):
    offering = make_offering()

    with pytest.raises(NotFound):
        query(make_teacher(make_offering()), offering.uuid)
    for who in (make_student(), actor("admin"), actor("teacher", mfa=False)):
        with pytest.raises(Forbidden):
            query(who, offering.uuid)


# F-ENR-12
def test_student_sees_own_requests():
    offering = make_offering()
    teacher = make_teacher(offering)
    request, _, student = apply(offering, teacher)
    apply(offering, teacher)
    commands.approve_join(teacher, [request.uuid])

    (mine,) = queries.my_requests(student)

    assert (mine.uuid, mine.offering_title, mine.status, mine.enrollment_status) == (
        request.uuid,
        "Поток",
        "approved",
        "active",
    )
    with pytest.raises(Unauthenticated):
        queries.my_requests(guest())
    with pytest.raises(Forbidden):
        queries.my_requests(teacher)
