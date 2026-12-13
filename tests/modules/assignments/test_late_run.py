"""Что меняет запуск SQL после срока, когда за отправкой сохранено время (WORK-CR-010)."""

from types import SimpleNamespace

import pytest
from assignment_support import attempt_setup, new_assignment, open_assignment, publish
from django.db import connection
from env_support import make_template
from submit_support import hours, set_due

from modules.assignments import commands, queries
from modules.assignments.exceptions import Conflict, LateRunRiskChanged, SubmissionPending
from modules.assignments.models import Attempt

pytestmark = pytest.mark.django_db


@pytest.fixture
def series():
    """Две начатые попытки заданий одной серии, база у них общая."""
    env = attempt_setup()
    group = commands.create_series(env.author, env.course.uuid, "Серия")
    template = make_template()
    pair = []
    for position in (1, 2):
        assignment = new_assignment(env.author, env.course, group.uuid, position)
        publish(env.author, assignment, template)
        open_assignment(env.teacher, env.offering, assignment)
        ref = commands.start_attempt(env.student, env.offering.uuid, assignment.uuid)
        scoped = SimpleNamespace(**vars(env) | {"assignment": assignment})
        pair.append(SimpleNamespace(env=scoped, attempt=ref.uuid))
    return env, *pair


def fail_in_time(work):
    """Отправка принята до срока и упала по вине платформы, срок уже прошёл."""
    set_due(work.env, hours(-1))
    Attempt.objects.filter(uuid=work.attempt).update(submit_accepted_at=hours(-2), submit_content_hash="a" * 64)


def kept(work):
    return Attempt.objects.get(uuid=work.attempt).submit_accepted_at


def test_the_shared_database_of_a_series_warns_from_the_neighbour_task(series):
    env, first, second = series
    fail_in_time(first)

    assert queries.late_run_risk(env.student, second.attempt) == "never"

    commands.drop_submit_time(env.student, second.attempt, "never")

    assert kept(first) is None
    assert queries.late_run_risk(env.student, second.attempt) is None


def test_the_time_survives_a_consent_to_another_outcome(series):
    env, first, second = series
    fail_in_time(first)

    with pytest.raises(LateRunRiskChanged) as err:
        commands.drop_submit_time(env.student, second.attempt, "later")

    assert err.value.risk == "never" and kept(first) is not None


def test_a_neighbour_before_its_deadline_keeps_its_time(series):
    env, first, second = series
    fail_in_time(first)
    set_due(second.env, hours(1))
    Attempt.objects.filter(uuid=second.attempt).update(submit_accepted_at=hours(-2), submit_content_hash="a" * 64)

    commands.drop_submit_time(env.student, second.attempt, "never")

    assert kept(first) is None and kept(second) is not None


# повторная отправка успела раньше запуска: время уже ушло в неё, SQL пускать нельзя
@pytest.mark.parametrize("status", ["submitting", "submitted"])
def test_a_run_is_refused_when_the_work_has_just_been_sent(series, status):
    env, first, _ = series
    fail_in_time(first)
    Attempt.objects.filter(uuid=first.attempt).update(status=status)

    with pytest.raises(Conflict):
        queries.late_run_risk(env.student, first.attempt)
    with pytest.raises(Conflict):
        commands.drop_submit_time(env.student, first.attempt, "never")

    assert kept(first) is not None


def send(work, at=None):
    """Отправка этой работы идёт прямо сейчас."""
    Attempt.objects.filter(uuid=work.attempt).update(
        status="submitting", submit_accepted_at=at or hours(-2), submit_content_hash="a" * 64
    )


def test_the_neighbour_cannot_change_the_database_of_a_late_submission_in_flight(series):
    env, first, second = series
    fail_in_time(first)
    send(first)

    with pytest.raises(SubmissionPending):
        queries.late_run_risk(env.student, second.attempt)
    with pytest.raises(SubmissionPending):
        commands.drop_submit_time(env.student, second.attempt, "never")

    assert kept(first) is not None


@pytest.mark.parametrize("due", [hours, None], ids=["before_due", "no_deadline"])
def test_a_submission_in_flight_does_not_block_the_neighbour_before_the_deadline(series, due):
    env, first, second = series
    if due:
        set_due(first.env, due(1))
    send(first)

    assert queries.late_run_risk(env.student, second.attempt) is None


def resubmit_after_first_read(work, fired):
    """Повторная отправка коммитится сразу после первого чтения попыток с этой базой."""

    def wrapper(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if not fired and sql.startswith("SELECT") and '"environment_uuid" = ' in sql:
            fired.append(True)
            Attempt.objects.filter(uuid=work.attempt).update(status="submitting")
        return result

    return connection.execute_wrapper(wrapper)


def test_a_resubmission_between_reads_is_not_missed(series):
    env, first, second = series
    fail_in_time(first)

    fired = []
    with resubmit_after_first_read(first, fired):
        assert queries.late_run_risk(env.student, second.attempt) == "never"
    assert fired
