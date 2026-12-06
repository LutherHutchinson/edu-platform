from decimal import Decimal
from uuid import uuid4

import pytest
from assignment_support import content, make_course, new_assignment
from course_support import ADMIN, make_offering, make_student, make_teacher
from django.db import IntegrityError, transaction
from people import actor, guest

from modules.assignments import commands
from modules.assignments.exceptions import Forbidden, NotFound, ValidationError, VersionConflict
from modules.assignments.models import LatePolicyVersion
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db

DEDUCTION = {"percent_per_day": 10, "max_penalty": 50}


def setup():
    course = make_course()
    offering = make_offering(course=course)
    return offering, make_teacher(offering), new_assignment(course=course)


def policy(who, offering, assignment, mode="deduction", params=DEDUCTION, number=None):
    return commands.set_late_policy(who, offering.uuid, assignment.uuid, mode, params, number)


# F-ASG-09
@pytest.mark.parametrize(
    ("mode", "params", "expected"),
    [
        ("deduction", {"percent_per_day": 10, "max_penalty": 50}, (Decimal("10"), Decimal("50"), None)),
        ("deduction", {"percent_per_day": Decimal("2.5"), "max_penalty": 100}, (Decimal("2.5"), Decimal("100"), None)),
        ("cap", {"cap_percent": 70}, (None, None, Decimal("70"))),
        ("manual", {}, (None, None, None)),
    ],
)
def test_teacher_sets_first_policy_version(mode, params, expected):
    offering, teacher, assignment = setup()

    ref = policy(teacher, offering, assignment, mode, params)

    assert (ref.number, ref.mode, ref.offering_uuid, ref.assignment_uuid) == (1, mode, offering.uuid, assignment.uuid)
    assert (ref.percent_per_day, ref.max_penalty, ref.cap_percent) == expected
    events = audit.events_for(ADMIN, ObjectRef("late_policy", ref.uuid))
    assert [e.action for e in events] == ["late_policy.set"]


# F-ASG-10
@pytest.mark.parametrize(
    ("mode", "params"),
    [
        ("deduction", {"percent_per_day": -1, "max_penalty": 50}),
        ("deduction", {"percent_per_day": 10, "max_penalty": 101}),
        ("deduction", {"percent_per_day": 10}),
        ("deduction", {"percent_per_day": 10, "max_penalty": 50, "cap_percent": 5}),
        ("deduction", {"percent_per_day": 1.5, "max_penalty": 50}),
        ("deduction", {"percent_per_day": True, "max_penalty": 50}),
        ("deduction", {"percent_per_day": "10", "max_penalty": 50}),
        ("deduction", {"percent_per_day": Decimal("1.234"), "max_penalty": 50}),
        ("cap", {"cap_percent": 100.5}),
        ("cap", {"cap_percent": -5}),
        ("cap", {}),
        ("cap", {"percent_per_day": 10}),
        ("manual", {"cap_percent": 10}),
        ("late", {}),
        (None, {}),
        ("manual", None),
        ("manual", [("a", 1)]),
    ],
)
def test_invalid_policy_is_rejected(mode, params):
    offering, teacher, assignment = setup()

    with pytest.raises(ValidationError):
        policy(teacher, offering, assignment, mode, params)

    assert not LatePolicyVersion.objects.exists()


def test_percent_bounds_are_inclusive():
    offering, teacher, assignment = setup()

    assert policy(teacher, offering, assignment, "cap", {"cap_percent": 0}).number == 1
    assert policy(teacher, offering, assignment, "cap", {"cap_percent": 100}, 1).number == 2


@pytest.mark.parametrize("bad", [None, "x", 1.5, True])
def test_malformed_identifiers_and_numbers_are_rejected(bad):
    offering, teacher, assignment = setup()

    with pytest.raises(ValidationError):
        commands.set_late_policy(teacher, bad, assignment.uuid, "manual", {}, None)
    with pytest.raises(ValidationError):
        commands.set_late_policy(teacher, offering.uuid, bad, "manual", {}, None)
    if bad is not None:
        with pytest.raises(ValidationError):
            commands.set_late_policy(teacher, offering.uuid, assignment.uuid, "manual", {}, bad)


# F-ASG-11
def test_stranger_teacher_does_not_see_the_offering():
    offering, _, assignment = setup()
    stranger = make_teacher(make_offering())

    with pytest.raises(NotFound):
        policy(stranger, offering, assignment)


def test_teacher_of_one_group_cannot_set_policy_for_the_offering():
    course = make_course()
    offering = make_offering(2, course=course)
    teacher = make_teacher(offering, group=offering.group_uuids[0])

    with pytest.raises(Forbidden):
        policy(teacher, offering, new_assignment(course=course))


@pytest.mark.parametrize("who", [make_student, content, lambda: actor("admin"), guest])
def test_other_roles_are_forbidden(who):
    offering, _, assignment = setup()

    with pytest.raises(Forbidden):
        policy(who(), offering, assignment)


def test_unknown_offering_and_foreign_assignment_are_not_found():
    offering, teacher, assignment = setup()

    with pytest.raises(NotFound):
        commands.set_late_policy(teacher, uuid4(), assignment.uuid, "manual", {}, None)
    with pytest.raises(NotFound):
        commands.set_late_policy(teacher, offering.uuid, uuid4(), "manual", {}, None)
    with pytest.raises(NotFound):
        policy(teacher, offering, new_assignment())


# F-ASG-12
def test_new_version_keeps_the_old_one():
    offering, teacher, assignment = setup()
    first = policy(teacher, offering, assignment)

    second = policy(teacher, offering, assignment, "cap", {"cap_percent": 60}, 1)

    assert (second.number, second.mode) == (2, "cap")
    old = LatePolicyVersion.objects.get(uuid=first.uuid)
    assert (old.number, old.mode, old.percent_per_day, old.cap_percent) == (1, "deduction", Decimal("10"), None)


def test_wrong_or_missing_expected_number_is_a_version_conflict():
    offering, teacher, assignment = setup()

    with pytest.raises(VersionConflict):
        policy(teacher, offering, assignment, number=1)
    policy(teacher, offering, assignment)
    for number in (None, 0, 2):
        with pytest.raises(VersionConflict):
            policy(teacher, offering, assignment, number=number)

    assert LatePolicyVersion.objects.count() == 1


def test_policies_of_different_offerings_and_assignments_are_independent():
    course = make_course()
    one, other = make_offering(course=course), make_offering(course=course)
    teacher = make_teacher(one)
    make_teacher_for = make_teacher(other)
    a, b = new_assignment(course=course), new_assignment(course=course)

    assert policy(teacher, one, a).number == 1
    assert policy(teacher, one, b).number == 1
    assert policy(make_teacher_for, other, a).number == 1


def test_failed_audit_leaves_no_policy(monkeypatch):
    offering, teacher, assignment = setup()

    def boom(*_a, **_k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(commands.audit, "record", boom)
    with pytest.raises(RuntimeError):
        policy(teacher, offering, assignment)

    assert not LatePolicyVersion.objects.exists()


@pytest.mark.parametrize(
    "values",
    [
        {"mode": "deduction"},
        {"mode": "deduction", "percent_per_day": 10},
        {"mode": "deduction", "max_penalty": 10},
        {"mode": "cap"},
        {"mode": "cap", "cap_percent": 10, "max_penalty": 5},
        {"mode": "manual", "cap_percent": 10},
    ],
)
def test_database_refuses_policy_without_required_params(values):
    offering, teacher, assignment = setup()
    ref = policy(teacher, offering, assignment, "manual", {})
    row = LatePolicyVersion.objects.get(uuid=ref.uuid)

    with pytest.raises(IntegrityError), transaction.atomic():
        LatePolicyVersion.objects.create(
            offering_id=offering.uuid, assignment=row.assignment, number=2, set_by_id=row.set_by_id, **values
        )
