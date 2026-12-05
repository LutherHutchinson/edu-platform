from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from course_support import make_invite, make_offering, make_student, make_teacher
from django.db import connection

from modules.academic_structure.models import GroupMembership
from modules.courses import commands
from modules.courses.exceptions import Conflict, RateLimited, ValidationError
from modules.courses.models import Enrollment, InviteCode, JoinRequest

pytestmark = pytest.mark.usefixtures("committed")


def race(*calls):
    barrier = Barrier(len(calls), timeout=10)

    def run(call):
        try:
            barrier.wait()
            return call()
        except (ValidationError, RateLimited) as err:
            return type(err).__name__
        finally:
            connection.close()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def used():
    return sorted(InviteCode.objects.values_list("used_count", flat=True))


# AC-001-15
@pytest.mark.parametrize("attempt", range(3))
def test_double_entry_creates_one_request(attempt):
    invite, student = make_invite(), make_student()

    first, second = race(*[lambda: commands.request_join(student, invite.code)] * 2)

    assert first == second
    assert (JoinRequest.objects.count(), used()) == (1, [1])


@pytest.mark.parametrize("attempt", range(3))
def test_two_codes_of_one_offering_create_one_request(attempt):
    offering = make_offering()
    teacher = make_teacher(offering)
    invites = [make_invite(offering, teacher) for _ in range(2)]
    student = make_student()

    first, second = race(*[lambda i=i: commands.request_join(student, i.code) for i in invites])

    assert first == second
    assert (JoinRequest.objects.count(), used()) == (1, [0, 1])


# AC-001-16
@pytest.mark.parametrize("attempt", range(3))
def test_last_use_is_taken_once(attempt):
    invite = make_invite(max_uses=1)
    students = [make_student(), make_student()]

    outcomes = race(*[lambda s=s: commands.request_join(s, invite.code) for s in students])

    assert sorted(o if isinstance(o, str) else "ok" for o in outcomes) == ["ValidationError", "ok"]
    assert (JoinRequest.objects.count(), used()) == (1, [1])


# F-ENR-07
@pytest.mark.parametrize("attempt", range(5))
def test_disable_and_request_do_not_overlap(attempt):
    offering = make_offering()
    teacher = make_teacher(offering)
    invite, student = make_invite(offering, teacher), make_student()

    _, outcome = race(
        lambda: commands.disable_invite(teacher, invite.uuid),
        lambda: commands.request_join(student, invite.code),
    )

    row = InviteCode.objects.get()
    request = JoinRequest.objects.first()
    assert row.disabled_at is not None
    if outcome == "ValidationError":
        assert (request, row.used_count) == (None, 0)
    else:
        assert request.created_at <= row.disabled_at
        assert row.used_count == 1


@pytest.mark.parametrize("attempt", range(3))
def test_last_wrong_attempt_is_not_shared(settings, attempt):
    settings.JOIN_FAILURE_LIMIT = 1
    student = make_student()

    outcomes = race(*[lambda: commands.request_join(student, "AAAA-AAAA-AAAA")] * 2)

    assert sorted(outcomes) == ["RateLimited", "ValidationError"]


def make_request(offering, teacher, student, group=0):
    return commands.request_join(student, make_invite(offering, teacher, group=group).code)


def decide(call):
    def run():
        try:
            result = call()
        except Conflict:
            return "conflict"
        return result[0].error or "ok" if isinstance(result, tuple) else "ok"

    return run


# AC-001-21
@pytest.mark.parametrize("attempt", range(5))
def test_one_decision_wins(attempt):
    offering = make_offering()
    teacher = make_teacher(offering)
    request = make_request(offering, teacher, make_student())

    outcomes = race(
        decide(lambda: commands.approve_join(teacher, [request.uuid])),
        decide(lambda: commands.reject_join(teacher, request.uuid)),
    )

    assert sorted(outcomes) == ["conflict", "ok"]
    approved = JoinRequest.objects.get().status == "approved"
    assert (Enrollment.objects.count(), GroupMembership.objects.count()) == ((1, 1) if approved else (0, 0))


# F-ENR-11
@pytest.mark.parametrize("attempt", range(5))
def test_approvals_into_different_groups_leave_one(attempt):
    offerings = [make_offering(), make_offering()]
    teachers = [make_teacher(o) for o in offerings]
    student = make_student()
    requests = [make_request(o, t, student) for o, t in zip(offerings, teachers, strict=True)]

    outcomes = race(
        *[decide(lambda t=t, r=r: commands.approve_join(t, [r.uuid])) for t, r in zip(teachers, requests, strict=True)]
    )

    assert sorted(outcomes) == ["conflict", "ok"]
    assert (Enrollment.objects.count(), GroupMembership.objects.count()) == (1, 1)
    assert JoinRequest.objects.filter(status="pending").count() == 1
