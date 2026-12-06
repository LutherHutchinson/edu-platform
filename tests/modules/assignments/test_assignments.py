from decimal import Decimal
from uuid import uuid4

import pytest
from assignment_support import content, make_course, new_assignment, publish
from course_support import ADMIN, make_offering, make_student, make_teacher
from env_support import make_template
from people import actor, guest

from modules.assignments import commands
from modules.assignments.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assignments.models import Assignment, AssignmentSeries, AssignmentVersion
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db


def actions(kind, uuid):
    return [e.action for e in audit.events_for(ADMIN, ObjectRef(kind, uuid))]


# F-ASG-01
def test_content_publishes_a_version_from_the_template():
    who, course, tpl = content(), make_course(), make_template()
    series = commands.create_series(who, course.uuid, "Серия")
    assignment = commands.create_assignment(who, course.uuid, series.uuid, 1, "select-basics", "graded")

    version = commands.publish_version(who, assignment.uuid, "Условие", "postgresql", tpl.uuid, Decimal("10"), 3)

    assert (version.number, version.engine, version.engine_version) == (1, "postgresql", "18")
    assert (version.max_score, version.max_attempts) == (Decimal("10"), 3)
    row = Assignment.objects.get(uuid=assignment.uuid)
    assert (row.current_version, row.series_position, row.slug, row.kind) == (1, 1, "select-basics", "graded")
    assert actions("assignment", assignment.uuid) == ["assignment.version_published"]
    assert AssignmentSeries.objects.get().title == "Серия"


# F-ASG-02
@pytest.mark.parametrize(
    "who", [lambda: actor("admin"), lambda: actor("teacher"), make_student, lambda: content(mfa=False), guest]
)
def test_only_content_with_mfa_writes_assignments(who):
    course, tpl = make_course(), make_template()
    assignment = new_assignment(course=course)
    before = (AssignmentSeries.objects.count(), Assignment.objects.count(), AssignmentVersion.objects.count())

    with pytest.raises(Forbidden):
        commands.create_series(who(), course.uuid, "Серия")
    with pytest.raises(Forbidden):
        commands.create_assignment(who(), course.uuid, None, None, "slug", "graded")
    with pytest.raises(Forbidden):
        commands.publish_version(who(), assignment.uuid, "Условие", "postgresql", tpl.uuid, Decimal("1"), 1)

    after = (AssignmentSeries.objects.count(), Assignment.objects.count(), AssignmentVersion.objects.count())
    assert after == before


# F-ASG-03
def test_unknown_course_template_and_assignment_are_not_found():
    who, tpl = content(), make_template()
    assignment = new_assignment(who)

    with pytest.raises(NotFound):
        commands.create_series(who, uuid4(), "Серия")
    with pytest.raises(NotFound):
        commands.create_assignment(who, uuid4(), None, None, "slug", "graded")
    with pytest.raises(NotFound):
        commands.publish_version(who, assignment.uuid, "Условие", "postgresql", uuid4(), Decimal("1"), 1)
    with pytest.raises(NotFound):
        commands.publish_version(who, uuid4(), "Условие", "postgresql", tpl.uuid, Decimal("1"), 1)


def test_duplicate_slug_and_series_position_are_conflicts():
    who, course = content(), make_course()
    series = commands.create_series(who, course.uuid, "Серия")
    commands.create_assignment(who, course.uuid, series.uuid, 1, "first", "graded")

    with pytest.raises(Conflict):
        commands.create_assignment(who, course.uuid, None, None, "first", "graded")
    with pytest.raises(Conflict):
        commands.create_assignment(who, course.uuid, series.uuid, 1, "second", "graded")
    commands.create_assignment(who, make_course().uuid, None, None, "first", "trainer")

    assert Assignment.objects.count() == 2


def test_series_of_another_course_is_not_found():
    who = content()
    series = commands.create_series(who, make_course().uuid, "Серия")

    with pytest.raises(NotFound):
        commands.create_assignment(who, make_course().uuid, series.uuid, 1, "slug", "graded")


@pytest.mark.parametrize(
    "kw",
    [
        {"slug": "Bad Slug"},
        {"slug": ""},
        {"slug": "-x"},
        {"slug": "x" * 64},
        {"kind": "exam"},
        {"position": 1},
        {"use_series": True},
        {"use_series": True, "position": 0},
        {"use_series": True, "position": True},
    ],
)
def test_invalid_assignment_fields_are_refused(kw):
    who, course = content(), make_course()
    series = commands.create_series(who, course.uuid, "Серия").uuid if kw.pop("use_series", False) else None
    args = {"slug": "slug", "kind": "graded", "position": None} | kw

    with pytest.raises(ValidationError):
        commands.create_assignment(who, course.uuid, series, args["position"], args["slug"], args["kind"])

    assert not Assignment.objects.exists()


@pytest.mark.parametrize("title", ["", "  ", None, "я" * 201])
def test_series_title_is_validated(title):
    with pytest.raises(ValidationError):
        commands.create_series(content(), make_course().uuid, title)


# F-ASG-04
@pytest.mark.parametrize(
    "kw",
    [
        {"max_score": Decimal("0")},
        {"max_score": Decimal("-1")},
        {"max_score": 1.5},
        {"max_score": True},
        {"max_score": Decimal("10001")},
        {"max_score": Decimal("1.234")},
        {"max_attempts": 0},
        {"max_attempts": True},
        {"max_attempts": 1001},
        {"statement": " "},
        {"statement": None},
        {"statement": "я" * 100_001},
        {"statement": "a\ud800b"},
        {"engine": "sqlite"},
    ],
)
def test_invalid_version_fields_are_refused(kw):
    who = content()
    assignment = new_assignment(who)

    with pytest.raises(ValidationError):
        publish(who, assignment, **kw)

    assert not AssignmentVersion.objects.exists()


# F-ASG-05
def test_next_version_keeps_the_previous_one():
    who = content()
    assignment = new_assignment(who)
    first = publish(who, assignment, statement="Первое")

    second = publish(who, assignment, statement="Второе", max_attempts=5)

    assert (first.number, second.number) == (1, 2)
    assert Assignment.objects.get().current_version == 2
    old = AssignmentVersion.objects.get(number=1)
    assert (old.statement, old.max_attempts) == ("Первое", 3)


# F-ASG-08
def test_failed_audit_leaves_no_version(monkeypatch):
    who = content()
    assignment = new_assignment(who)

    def broken(*args, **kwargs):
        raise RuntimeError("audit is down")

    monkeypatch.setattr(commands.audit, "record", broken)

    with pytest.raises(RuntimeError):
        publish(who, assignment)

    assert not AssignmentVersion.objects.exists()
    assert Assignment.objects.get().current_version is None


def test_teacher_of_an_offering_still_cannot_publish():
    offering = make_offering()
    teacher = make_teacher(offering)
    assignment = new_assignment()

    with pytest.raises(Forbidden):
        publish(teacher, assignment)


@pytest.mark.parametrize("position", [1001, 10**10])
def test_series_position_has_an_upper_bound(position):
    who = content()
    course = make_course()
    series = commands.create_series(who, course.uuid, "Серия")

    with pytest.raises(ValidationError):
        commands.create_assignment(who, course.uuid, series.uuid, position, "a-1", "graded")
