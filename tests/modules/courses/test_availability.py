from datetime import timedelta
from uuid import uuid4

import pytest
from course_support import ADMIN, interval, make_offering, make_student, make_teacher
from django.utils import timezone
from people import actor, guest

from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands
from modules.courses.contracts import Target
from modules.courses.exceptions import Forbidden, NotFound, ValidationError, VersionConflict
from modules.courses.models import AvailabilityRule

pytestmark = pytest.mark.django_db


def set_rule(who, offering, group=0, target=None, window=None, version=None):
    opens, closes = window or interval()
    target = target or Target("resource", uuid4())
    return commands.set_availability(who, offering.uuid, offering.group_uuids[group], target, opens, closes, version)


def actions(rule):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef("availability_rule", rule.uuid))]


# F-AVL-01
def test_teacher_opens_target_for_group():
    offering = make_offering()
    teacher = make_teacher(offering)
    opens, closes = interval()

    rule = set_rule(teacher, offering, window=(opens, closes))

    assert (rule.group_uuid, rule.opens_at, rule.closes_at, rule.version) == (offering.group_uuids[0], opens, closes, 1)
    assert rule.target_type == "resource"
    assert actions(rule) == ["availability.set"]


# F-AVL-02
def test_foreign_offering_is_hidden():
    offering = make_offering()

    with pytest.raises(NotFound):
        set_rule(make_teacher(make_offering()), offering)

    assert not AvailabilityRule.objects.exists()


def test_teacher_of_other_group_is_refused():
    offering = make_offering(count=2)
    teacher = make_teacher(offering, group=offering.group_uuids[1])

    with pytest.raises(Forbidden):
        set_rule(teacher, offering, group=0)

    assert not AvailabilityRule.objects.exists()


# F-AVL-03
@pytest.mark.parametrize("who", [make_student, lambda: actor("teacher", mfa=False), lambda: actor("admin"), guest])
def test_only_teacher_with_mfa_sets_availability(who):
    offering = make_offering()

    with pytest.raises(Forbidden):
        set_rule(who(), offering)

    assert not AvailabilityRule.objects.exists()


# F-AVL-04
def test_closing_must_follow_opening():
    offering = make_offering()
    teacher = make_teacher(offering)
    opens = timezone.now() + timedelta(hours=1)

    for window in [(opens, opens), (opens, opens - timedelta(minutes=1))]:
        with pytest.raises(ValidationError):
            set_rule(teacher, offering, window=window)

    assert not AvailabilityRule.objects.exists()


def test_naive_time_and_unknown_target_are_rejected():
    offering = make_offering()
    teacher = make_teacher(offering)
    naive = (timezone.now().replace(tzinfo=None), timezone.now().replace(tzinfo=None) + timedelta(hours=1))

    with pytest.raises(ValidationError):
        set_rule(teacher, offering, window=naive)
    with pytest.raises(ValidationError):
        set_rule(teacher, offering, target=Target("lecture", uuid4()))
    with pytest.raises(ValidationError):
        commands.set_availability(teacher, offering.uuid, uuid4(), Target("resource", uuid4()), *interval(), None)


# F-AVL-05
def test_rule_is_changed_with_current_version():
    offering = make_offering()
    teacher = make_teacher(offering)
    first = set_rule(teacher, offering)
    window = interval(start=48, hours=2)

    second = commands.set_availability(
        teacher,
        offering.uuid,
        first.group_uuid,
        Target(first.target_type, first.target_uuid),
        *window,
        first.version,
    )

    assert (second.uuid, second.version, second.opens_at, second.closes_at) == (first.uuid, 2, *window)
    assert AvailabilityRule.objects.count() == 1
    assert actions(second) == ["availability.set", "availability.set"]


# F-AVL-06
@pytest.mark.parametrize("version", [None, 0, 2])
def test_stale_or_missing_version_is_conflict(version):
    offering = make_offering()
    teacher = make_teacher(offering)
    first = set_rule(teacher, offering)

    with pytest.raises(VersionConflict):
        commands.set_availability(
            teacher,
            offering.uuid,
            first.group_uuid,
            Target(first.target_type, first.target_uuid),
            *interval(start=72),
            version,
        )

    row = AvailabilityRule.objects.get()
    assert (row.version, row.opens_at, row.closes_at) == (1, first.opens_at, first.closes_at)


def test_first_call_with_version_is_conflict():
    offering = make_offering()

    with pytest.raises(VersionConflict):
        set_rule(make_teacher(offering), offering, version=1)

    assert not AvailabilityRule.objects.exists()


def test_rules_of_different_groups_and_targets_are_separate():
    offering = make_offering(count=2)
    teacher = make_teacher(offering)
    target = Target("resource", uuid4())

    set_rule(teacher, offering, group=0, target=target)
    set_rule(teacher, offering, group=1, target=target)
    set_rule(teacher, offering, group=0)

    assert AvailabilityRule.objects.count() == 3


# F-AVL-08
def test_failed_audit_leaves_no_rule(monkeypatch):
    offering = make_offering()
    teacher = make_teacher(offering)

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        set_rule(teacher, offering)

    assert not AvailabilityRule.objects.exists()


def test_failed_audit_keeps_existing_rule(monkeypatch):
    offering = make_offering()
    teacher = make_teacher(offering)
    first = set_rule(teacher, offering)

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        commands.set_availability(
            teacher,
            offering.uuid,
            first.group_uuid,
            Target(first.target_type, first.target_uuid),
            *interval(start=72),
            first.version,
        )

    row = AvailabilityRule.objects.get()
    assert (row.version, row.opens_at, row.closes_at) == (1, first.opens_at, first.closes_at)


@pytest.mark.parametrize("target", [None, "resource", Target("resource", "not-a-uuid"), Target("resource", None)])
def test_malformed_target_is_validation_error(target):
    offering = make_offering()

    with pytest.raises(ValidationError):
        commands.set_availability(
            make_teacher(offering), offering.uuid, offering.group_uuids[0], target, *interval(), None
        )

    assert not AvailabilityRule.objects.exists()
