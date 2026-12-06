import logging
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from course_support import ADMIN, make_invite, make_offering, make_student, make_teacher, tomorrow
from django.db import IntegrityError, connection
from django.utils import timezone
from people import actor, guest

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands
from modules.courses.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    RateLimited,
    Unauthenticated,
    ValidationError,
)
from modules.courses.models import CourseOffering, Enrollment, InviteCode, JoinRequest

pytestmark = pytest.mark.django_db


def actions(kind, uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef(kind, uuid))]


def row(invite):
    return InviteCode.objects.get(uuid=invite.uuid)


def expire(invite):
    InviteCode.objects.filter(uuid=invite.uuid).update(expires_at=timezone.now() - timedelta(seconds=1))


def enroll(request, student):
    JoinRequest.objects.filter(uuid=request.uuid).update(status="approved")
    offering = CourseOffering.objects.get(uuid=request.offering_uuid)
    return Enrollment.objects.create(offering=offering, user_id=student.user_uuid)


def test_teacher_creates_invite():
    offering = make_offering()
    teacher = make_teacher(offering)

    invite = commands.create_invite(teacher, offering.uuid, offering.group_uuids[0], tomorrow(), 5)

    assert (invite.offering_uuid, invite.group_uuid, invite.max_uses) == (offering.uuid, offering.group_uuids[0], 5)
    assert len(invite.code.replace("-", "")) == 12
    assert (row(invite).used_count, row(invite).created_by_id) == (0, teacher.user_uuid)
    assert actions("invite_code", invite.uuid) == ["invite.created"]


# F-ENR-01
@pytest.mark.parametrize("who", [actor(), actor("admin"), actor("teacher", mfa=False), guest()])
def test_only_teacher_with_mfa_creates_invite(who):
    offering = make_offering()

    with pytest.raises(Forbidden):
        commands.create_invite(who, offering.uuid, offering.group_uuids[0], tomorrow(), None)

    assert not InviteCode.objects.exists()


def test_foreign_offering_is_hidden_and_foreign_group_is_forbidden():
    offering, other = make_offering(2), make_offering()
    teacher = make_teacher(offering, offering.group_uuids[0])

    with pytest.raises(NotFound):
        commands.create_invite(teacher, other.uuid, other.group_uuids[0], tomorrow(), None)
    with pytest.raises(NotFound):
        commands.create_invite(teacher, uuid4(), offering.group_uuids[0], tomorrow(), None)
    with pytest.raises(Forbidden):
        commands.create_invite(teacher, offering.uuid, offering.group_uuids[1], tomorrow(), None)

    assert not InviteCode.objects.exists()


@pytest.mark.parametrize(
    ("expires_at", "max_uses"),
    [
        (timezone.now() - timedelta(seconds=1), None),
        (datetime(2999, 1, 1), None),
        (None, None),
        (tomorrow(), 0),
        (tomorrow(), True),
        (tomorrow(), 2**31),
    ],
)
def test_invalid_invite_is_rejected(expires_at, max_uses):
    offering = make_offering()
    teacher = make_teacher(offering)

    with pytest.raises(ValidationError):
        commands.create_invite(teacher, offering.uuid, offering.group_uuids[0], expires_at, max_uses)

    assert not InviteCode.objects.exists()


def test_invite_group_must_belong_to_offering():
    offering = make_offering()
    teacher = make_teacher(offering)

    with pytest.raises(ValidationError):
        commands.create_invite(teacher, offering.uuid, make_offering().group_uuids[0], tomorrow(), None)


# AC-001-03
def test_code_creates_pending_request_without_access():
    invite, student = make_invite(), make_student()

    request = commands.request_join(student, invite.code)

    assert (request.status, request.offering_uuid, request.group_uuid) == (
        "pending",
        invite.offering_uuid,
        invite.group_uuid,
    )
    assert not Enrollment.objects.exists()
    assert row(invite).used_count == 1
    assert actions("join_request", request.uuid) == ["join.requested"]


def test_code_is_read_in_any_case_with_spaces():
    invite = make_invite()

    typed = f"  {invite.code.lower().replace('-', ' ')} "

    assert commands.request_join(make_student(), typed).status == "pending"


# AC-001-04, F-ENR-02
def test_bad_codes_look_the_same():
    offering = make_offering()
    teacher = make_teacher(offering)
    expired, disabled, used = (make_invite(offering, teacher, 1) for _ in range(3))
    expire(expired)
    commands.disable_invite(teacher, disabled.uuid)
    commands.request_join(make_student(), used.code)

    errors = set()
    for typed in ("AAAA-AAAA-AAAA", expired.code, disabled.code, used.code, "", "x" * 500, None):
        with pytest.raises(ValidationError) as err:
            commands.request_join(make_student(), typed)
        errors.add(str(err.value))

    assert len(errors) == 1
    assert JoinRequest.objects.count() == 1


# F-ENR-03
def test_code_value_is_not_stored(caplog):
    caplog.set_level(logging.DEBUG)
    invite = make_invite()
    commands.request_join(make_student(), invite.code)

    with connection.cursor() as cur:
        dump = ""
        for table in ("courses_invitecode", "courses_joinrequest", "audit_auditevent"):
            cur.execute(f"SELECT string_agg(t::text, ' ') FROM {table} t")
            dump += cur.fetchone()[0]

    for value in (invite.code, invite.code.replace("-", "")):
        assert value not in dump
        assert value not in caplog.text


# F-ENR-04
@pytest.mark.parametrize("role", ["teacher", "admin", "content"])
def test_staff_cannot_join(role):
    invite = make_invite()

    with pytest.raises(Forbidden):
        commands.request_join(actor(role), invite.code)

    assert row(invite).used_count == 0


def test_guest_cannot_join():
    with pytest.raises(Unauthenticated):
        commands.request_join(guest(), make_invite().code)


# AC-001-13
@pytest.mark.parametrize("approved", [False, True])
def test_repeat_returns_existing_request(approved):
    offering = make_offering()
    teacher = make_teacher(offering)
    invite, student = make_invite(offering, teacher, 1), make_student()
    first = commands.request_join(student, invite.code)
    if approved:
        enroll(first, student)
    commands.disable_invite(teacher, invite.uuid)

    second = commands.request_join(student, invite.code)

    assert (second.uuid, second.status) == (first.uuid, "approved" if approved else "pending")
    assert (JoinRequest.objects.count(), row(invite).used_count) == (1, 1)


# F-ENR-05
def test_rejected_request_can_be_repeated():
    invite, student = make_invite(), make_student()
    first = commands.request_join(student, invite.code)
    JoinRequest.objects.filter(uuid=first.uuid).update(status="rejected")

    second = commands.request_join(student, invite.code)

    assert second.uuid != first.uuid
    assert row(invite).used_count == 2


# AC-001-12
def test_disabling_keeps_enrollments():
    offering = make_offering()
    teacher = make_teacher(offering)
    invite, student = make_invite(offering, teacher), make_student()
    enroll(commands.request_join(student, invite.code), student)

    commands.disable_invite(teacher, invite.uuid)
    commands.disable_invite(teacher, invite.uuid)

    assert row(invite).disabled_at is not None
    assert Enrollment.objects.get().status == "active"
    assert actions("invite_code", invite.uuid) == ["invite.created", "invite.disabled"]


def test_disable_checks_area():
    offering = make_offering(2)
    invite = make_invite(offering)
    neighbour = make_teacher(offering, offering.group_uuids[1])
    stranger = make_teacher(make_offering())

    for who, error in ((make_student(), Forbidden), (neighbour, Forbidden), (stranger, NotFound)):
        with pytest.raises(error):
            commands.disable_invite(who, invite.uuid)

    assert row(invite).disabled_at is None


# F-ENR-14
def test_closed_offering_takes_no_requests():
    invite = make_invite()
    CourseOffering.objects.filter(uuid=invite.offering_uuid).update(status="closed")

    with pytest.raises(Conflict):
        commands.request_join(make_student(), invite.code)

    assert row(invite).used_count == 0


# AC-001-11, F-ENR-06
def test_wrong_codes_exhaust_user_limit(settings):
    settings.JOIN_FAILURE_LIMIT = 2
    invite, student = make_invite(), make_student()
    for _ in range(2):
        with pytest.raises(ValidationError):
            commands.request_join(student, "AAAA-AAAA-AAAA")

    with pytest.raises(RateLimited):
        commands.request_join(student, invite.code)

    assert commands.request_join(make_student(), invite.code).status == "pending"


def test_successful_entries_are_free(settings):
    settings.JOIN_FAILURE_LIMIT = 1
    invite, student = make_invite(), make_student()

    for _ in range(3):
        commands.request_join(student, invite.code)


def test_wrong_codes_exhaust_address_limit(settings):
    settings.JOIN_ADDR_LIMIT = 2
    invite = make_invite()

    def from_one_address():
        return replace(make_student(), client_addr="10.9.9.9")

    for _ in range(2):
        with pytest.raises(ValidationError):
            commands.request_join(from_one_address(), "AAAA-AAAA-AAAA")

    with pytest.raises(RateLimited):
        commands.request_join(from_one_address(), invite.code)


def test_unexpected_integrity_error_is_not_swallowed(monkeypatch):
    invite = make_invite()

    def broken(**kwargs):
        raise IntegrityError("fk")

    monkeypatch.setattr(JoinRequest.objects, "create", broken)

    with pytest.raises(IntegrityError):
        commands.request_join(make_student(), invite.code)
