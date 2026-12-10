"""Условие задания и своя попытка для страницы студента (WORK-M1A-019)."""

import pytest
from assignment_support import attempt_setup, new_assignment, open_assignment, publish
from course_support import enroll, interval, make_offering
from env_support import make_template
from people import guest

from modules.assignments import commands, queries
from modules.assignments.exceptions import Forbidden, NotFound
from modules.courses import commands as courses
from modules.courses.contracts import Target

pytestmark = pytest.mark.django_db


def statement(env, who=None, assignment=None):
    return queries.get_statement(who or env.student, env.offering.uuid, (assignment or env.assignment).uuid)


def attempt(env, who=None):
    return queries.get_attempt(who or env.student, env.offering.uuid, env.assignment.uuid)


def start(env):
    return commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)


def close(env):
    target = Target("assignment", env.assignment.uuid)
    window = interval(start=-3, hours=1)
    courses.set_availability(env.teacher, env.offering.uuid, env.offering.group_uuids[0], target, *window, 1)


def test_an_open_assignment_gives_the_current_statement():
    env = attempt_setup(statement="# Выборка\n\nВыберите всех студентов.")

    ref = statement(env)

    assert ref.statement == "# Выборка\n\nВыберите всех студентов."
    assert (ref.version, ref.engine, ref.engine_version, ref.max_attempts) == (1, "postgresql", "18", 3)


def test_a_closed_assignment_hides_the_statement_before_the_first_attempt():
    env = attempt_setup()
    close(env)

    with pytest.raises(NotFound):
        statement(env)


def test_a_statement_needs_an_open_published_assignment_of_this_course():
    env = attempt_setup()
    draft = new_assignment(env.author, env.course)
    open_assignment(env.teacher, env.offering, draft)
    hidden = new_assignment(env.author, env.course)
    publish(env.author, hidden)
    other = attempt_setup()

    for assignment in (draft, hidden, other.assignment):
        with pytest.raises(NotFound):
            statement(env, assignment=assignment)


def test_a_statement_is_not_given_outside_the_offering():
    env = attempt_setup()
    stranger = attempt_setup().student

    with pytest.raises(NotFound):
        statement(env, who=stranger)
    with pytest.raises(NotFound):
        queries.get_statement(env.student, make_offering().uuid, env.assignment.uuid)
    with pytest.raises(Forbidden):
        statement(env, who=guest())


def test_there_is_no_attempt_before_the_start():
    env = attempt_setup()

    assert attempt(env) is None


def test_an_attempt_keeps_the_statement_of_its_version_and_the_drafts():
    env = attempt_setup(statement="Старое условие")
    ref = start(env)
    commands.save_answer(env.student, ref.uuid, "sql", "SELECT 1", None)
    publish(env.author, env.assignment, make_template(), statement="Новое условие")

    view = attempt(env)

    assert view.ref == ref
    assert (view.statement.statement, view.statement.version) == ("Старое условие", 1)
    assert (view.drafts["sql"].content, view.drafts["sql"].revision) == ("SELECT 1", 1)
    assert statement(env).statement == "Новое условие"


def test_a_closed_assignment_still_shows_the_own_attempt():
    env = attempt_setup()
    ref = start(env)
    commands.save_answer(env.student, ref.uuid, "sql", "SELECT 2", None)
    close(env)

    view = attempt(env)

    assert view.drafts["sql"].content == "SELECT 2"


def test_another_student_sees_no_foreign_attempt():
    env = attempt_setup()
    start(env)
    neighbour = enroll(env.offering, env.teacher)

    assert attempt(env, who=neighbour) is None
    with pytest.raises(NotFound):
        attempt(env, who=attempt_setup().student)
    with pytest.raises(Forbidden):
        attempt(env, who=guest())
