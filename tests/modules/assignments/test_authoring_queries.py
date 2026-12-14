"""Запросы автора заданий и защита от двух версий (WORK-M1A-027, срез 4)."""

from decimal import Decimal

import pytest
from assignment_support import content, make_course, new_assignment, publish
from people import actor, guest, make_user

from modules.assessment import commands as assessment
from modules.assessment import queries as criteria_queries
from modules.assignments import commands, queries
from modules.assignments.exceptions import VersionConflict
from modules.assignments.models import AssignmentVersion
from shared.errors import Forbidden

pytestmark = pytest.mark.django_db

CRITERIA = [{"key": "a", "weight": 1, "title": "Первый"}]
TESTS = {"a": {"query": "SELECT 1", "expected": {"columns": ["x"], "rows": [[1]]}}}


def test_version_source_returns_the_current_text():
    who, course = content(), make_course()
    item = new_assignment(who, course=course, slug="fields")
    assert queries.version_source(who, item.uuid).number == 0

    publish(who, item, statement="# Поля")

    source = queries.version_source(who, item.uuid)
    assert (source.number, source.statement, source.max_score) == (1, "# Поля", Decimal("10"))
    (row,) = queries.list_assignments(who, course.uuid)
    assert (row.title, row.slug, row.current_version) == ("Поля", "fields", 1)


def test_a_stale_expected_number_publishes_nothing():
    who = content()
    item = new_assignment(who)
    publish(who, item)
    tpl = AssignmentVersion.objects.get().environment_template_id

    with pytest.raises(VersionConflict):
        commands.publish_version(who, item.uuid, "Ещё", "postgresql", tpl, Decimal("1"), 1, 0)

    assert AssignmentVersion.objects.count() == 1


def test_criteria_are_compared_without_returning_the_tests():
    who = content()
    item = new_assignment(who)
    version = publish(who, item).uuid
    assert criteria_queries.same_criteria(who, version, None, None, None)

    assessment.publish_criteria(who, version, CRITERIA, TESTS, {})

    assert criteria_queries.same_criteria(who, version, CRITERIA, TESTS, {})
    assert not criteria_queries.same_criteria(who, version, None, None, None)
    other = {"a": TESTS["a"] | {"query": "SELECT 2"}}
    assert not criteria_queries.same_criteria(who, version, CRITERIA, other, {})
    (public,) = criteria_queries.published_criteria(who, version)
    assert public == {"key": "a", "weight": "1", "title": "Первый"}


@pytest.mark.parametrize("who", ["teacher", "admin", "no_mfa", "guest"])
def test_author_queries_refuse_others(who):
    course = make_course()
    item = new_assignment(course=course)
    version = publish(content(), item).uuid
    user = make_user().uuid
    other = {
        "teacher": actor("teacher", user=user, mfa=True),
        "admin": actor("admin", user=user, mfa=True),
        "no_mfa": content(mfa=False),
        "guest": guest(),
    }[who]

    calls = [
        (queries.list_series, course.uuid),
        (queries.list_assignments, course.uuid),
        (queries.version_source, item.uuid),
        (criteria_queries.published_criteria, version),
        (criteria_queries.same_criteria, version, None, None, None),
    ]
    for query, *args in calls:
        with pytest.raises(Forbidden):
            query(other, *args)


def test_a_series_with_the_same_title_is_reused():
    who, course = content(), make_course()

    first = commands.create_series(who, course.uuid, "Неделя 1")
    again = commands.create_series(who, course.uuid, " Неделя 1 ")

    assert again.uuid == first.uuid
    assert len(queries.list_series(who, course.uuid)) == 1
