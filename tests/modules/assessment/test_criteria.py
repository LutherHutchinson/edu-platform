from decimal import Decimal
from uuid import uuid4

import pytest
from assignment_support import attempt_setup, content, publish
from course_support import ADMIN
from django.db import ProgrammingError, connection, transaction
from people import actor, guest

from modules.assessment import commands
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assessment.models import CriteriaVersion, TestSet
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef

pytestmark = pytest.mark.django_db

CRITERIA = [{"key": "count", "weight": "3", "title": "Число строк"}, {"key": "sum", "weight": "7", "title": "Сумма"}]
TESTS = {
    "count": {"query": "SELECT count(*) AS n FROM t", "expected": {"columns": ["n"], "rows": [[3]]}},
    "sum": {"query": "SELECT sum(x) AS s FROM t", "expected": {"columns": ["s"], "rows": [[10]]}},
}


def version(env=None):
    env = env or attempt_setup()
    return env, publish(env.author, env.assignment)


def publish_criteria(env, ref, criteria=None, tests=None, options=None, who=None):
    return commands.publish_criteria(
        who or env.author,
        ref.uuid,
        CRITERIA if criteria is None else criteria,
        TESTS if tests is None else tests,
        {"ordered": False} if options is None else options,
    )


# AC-010-11, 12
def test_a_content_author_publishes_criteria_for_a_version_of_the_task():
    env, ref = version()

    got = publish_criteria(env, ref)

    row = CriteriaVersion.objects.get()
    assert (got.uuid, got.assignment_version, got.checksum) == (row.uuid, ref.uuid, row.checksum)
    assert [(c.key, c.weight, c.title) for c in got.criteria] == [
        ("count", Decimal("3"), "Число строк"),
        ("sum", Decimal("7"), "Сумма"),
    ]
    assert got.options == {"ordered": False}
    assert len(row.checksum) == 64


def test_hidden_queries_and_the_reference_live_only_in_the_test_set():
    env, ref = version()
    got = publish_criteria(env, ref)

    text = repr(got) + repr(CriteriaVersion.objects.get().criteria)
    assert "SELECT" not in text and "expected" not in text
    assert TestSet.objects.get().manifest["count"]["expected"]["rows"] == [[3]]


def test_publishing_is_written_to_the_audit_log():
    env, ref = version()
    got = publish_criteria(env, ref)

    actions = [e.action for e in audit.events_for(ADMIN, ObjectRef("criteria_version", got.uuid))]
    assert actions == ["criteria.published"]


@pytest.mark.parametrize("who", ["no_mfa", "student", "teacher", "guest", "admin"])
def test_only_the_content_role_with_mfa_publishes(who):
    env, ref = version()
    people = {
        "no_mfa": content(mfa=False),
        "student": env.student,
        "teacher": env.teacher,
        "guest": guest(),
        "admin": actor("admin"),
    }

    with pytest.raises(Forbidden):
        publish_criteria(env, ref, who=people[who])

    assert CriteriaVersion.objects.count() == 0


def test_an_unknown_version_of_a_task_is_not_found():
    env, ref = version()

    with pytest.raises(NotFound):
        commands.publish_criteria(env.author, uuid4(), CRITERIA, TESTS, {})


def test_a_second_publication_for_the_same_version_is_a_conflict():
    env, ref = version()
    publish_criteria(env, ref)

    with pytest.raises(Conflict):
        publish_criteria(env, ref, tests={**TESTS, "sum": {**TESTS["sum"], "query": "SELECT 2"}})

    assert CriteriaVersion.objects.count() == 1


# AC-010-11: новая версия критериев не трогает прежнюю
def test_criteria_of_an_older_version_stay_as_they_were_when_a_new_version_is_published():
    env, ref = version()
    old = publish_criteria(env, ref)
    newer = publish(env.author, env.assignment)

    new = publish_criteria(env, newer, criteria=[{"key": "only", "weight": "1", "title": "Один"}], tests={
        "only": {"query": "SELECT 1 AS a", "expected": {"columns": ["a"], "rows": [[1]]}}
    })  # fmt: skip

    assert new.uuid != old.uuid and new.assignment_version == newer.uuid
    assert CriteriaVersion.objects.get(uuid=old.uuid).checksum == old.checksum


# AC-010-12
def test_the_row_order_is_not_significant_unless_the_options_say_so():
    env, ref = version()

    got = publish_criteria(env, ref, options={})

    assert got.options == {"ordered": False}


def test_options_can_make_the_order_significant():
    env, ref = version()

    assert publish_criteria(env, ref, options={"ordered": True}).options == {"ordered": True}


@pytest.mark.parametrize(
    "criteria",
    [
        [],
        "x",
        [{"key": "a", "weight": "1"}],
        [{"key": "A b", "weight": "1", "title": "t"}],
        [{"key": "a", "weight": "0", "title": "t"}],
        [{"key": "a", "weight": "-1", "title": "t"}],
        [{"key": "a", "weight": "abc", "title": "t"}],
        [{"key": "a", "weight": "1", "title": ""}],
        [{"key": "a", "weight": "1", "title": "t"}, {"key": "a", "weight": "1", "title": "u"}],
        [{"key": "a", "weight": "1", "title": "t", "extra": 1}],
        [{"key": f"k{i}", "weight": "1", "title": "t"} for i in range(51)],
    ],
)
def test_malformed_criteria_are_refused(criteria):
    env, ref = version()

    with pytest.raises(ValidationError):
        publish_criteria(env, ref, criteria=criteria, tests={"a": TESTS["count"]})

    assert CriteriaVersion.objects.count() == 0


@pytest.mark.parametrize(
    "tests",
    [
        {},
        {"count": TESTS["count"]},
        {**TESTS, "extra": TESTS["count"]},
        {**TESTS, "sum": {"query": "", "expected": TESTS["sum"]["expected"]}},
        {**TESTS, "sum": {"query": "SELECT 1"}},
        {**TESTS, "sum": {"query": "SELECT 1", "expected": {"columns": ["s"]}}},
        {**TESTS, "sum": {"query": "SELECT 1", "expected": {"columns": ["s"], "rows": "x"}}},
        {**TESTS, "sum": {"query": "SELECT 1", "expected": {"columns": ["s"], "rows": [[1, 2]]}}},
        {**TESTS, "sum": {"query": "SELECT 1", "expected": {"columns": ["s"], "rows": [[1]]}, "extra": 1}},
        {**TESTS, "sum": {"query": "x\x00", "expected": {"columns": ["s"], "rows": [[1]]}}},
    ],
)
def test_tests_must_match_the_criteria_and_have_a_complete_reference(tests):
    env, ref = version()

    with pytest.raises(ValidationError):
        publish_criteria(env, ref, tests=tests)


@pytest.mark.parametrize("options", [{"ordered": "yes"}, {"unknown": 1}, "x", None])
def test_unknown_or_malformed_options_are_refused(options):
    env, ref = version()

    with pytest.raises(ValidationError):
        commands.publish_criteria(env.author, ref.uuid, CRITERIA, TESTS, options)


# AC-010-05: у приложения нет прав изменять и удалять версии критериев и наборы тестов
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE assessment_criteriaversion SET checksum = 'x'",
        "DELETE FROM assessment_criteriaversion",
        "UPDATE assessment_testset SET manifest = '{}'",
        "DELETE FROM assessment_testset",
        "TRUNCATE assessment_testset",
    ],
)
def test_published_criteria_and_tests_cannot_be_changed_or_deleted(statement):
    env, ref = version()
    publish_criteria(env, ref)

    with pytest.raises(ProgrammingError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute(statement)

    assert CriteriaVersion.objects.count() == 1


def test_publication_keeps_the_declared_types_in_the_hidden_manifest():
    env, ref = version()
    expected = {
        "columns": ["code", "amount", "flag"],
        "column_types": ["text", "numeric", None],
        "rows": [["7.00", "007.00", True], [None, None, False]],
    }
    tests = TESTS | {"sum": {"query": "SELECT code, amount, flag FROM t", "expected": expected}}

    publish_criteria(env, ref, tests=tests)

    stored = TestSet.objects.get().manifest
    assert stored["sum"]["expected"] == expected
    assert stored["count"] == TESTS["count"]


@pytest.mark.parametrize(
    ("column_types", "value"),
    [
        ([], "7"),
        (None, "7"),
        ("text", "7"),
        (["text", "numeric"], "7"),
        (["unknown"], "7"),
        ([["text"]], "7"),
        (["text"], 7),
        (["numeric"], True),
        (["numeric"], "NaN"),
        (["numeric"], "abc"),
    ],
)
def test_publication_rejects_invalid_column_types_and_values(column_types, value):
    env, ref = version()
    expected = {"columns": ["s"], "column_types": column_types, "rows": [[value]]}
    tests = TESTS | {"sum": {"query": "SELECT s FROM t", "expected": expected}}

    with pytest.raises(ValidationError):
        publish_criteria(env, ref, tests=tests)

    assert not TestSet.objects.exists()
