from uuid import uuid4

import pytest
from assessment_support import hidden_tests, outcomes, published, service, submission_of
from assignment_support import attempt_setup, publish
from course_support import ADMIN, make_offering, make_teacher
from people import actor, guest

from modules.assessment import commands
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, Unavailable
from modules.assessment.models import AssessmentRun
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.operations.models import OutboxMessage

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def ready():
    env = attempt_setup()
    criteria = published(env)
    return env, criteria, submission_of(env)


# AC-010-01
def test_the_service_starts_the_first_run_pinned_to_the_criteria_of_the_task_version():
    env, criteria, sub = ready()

    run = commands.start_run(service(), sub.uuid)

    assert (run.submission, run.number, run.status, run.criteria_version) == (sub.uuid, 1, "queued", criteria.uuid)
    assert AssessmentRun.objects.count() == 1
    actions = [e.action for e in audit.events_for(ADMIN, ObjectRef("assessment_run", run.uuid))]
    assert actions == ["assessment.run_started"]


# AC-010-13
def test_a_redelivery_returns_the_same_run():
    _, _, sub = ready()
    first = commands.start_run(service(), sub.uuid)

    again = commands.start_run(service(), sub.uuid)

    assert again == first
    assert AssessmentRun.objects.count() == 1


def test_a_redelivery_after_a_technical_failure_does_not_start_another_run():
    _, _, sub = ready()
    first = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), first.uuid, "runner_unavailable")

    assert commands.start_run(service(), sub.uuid).uuid == first.uuid


# AC-010-11
def test_the_run_keeps_the_criteria_of_the_version_the_submission_was_made_for():
    env, old, sub = ready()
    newer = publish(env.author, env.assignment)
    commands.publish_criteria(
        env.author, newer.uuid, [{"key": "only", "weight": "1", "title": "Один"}], hidden_tests(["only"]), {}
    )

    assert commands.start_run(service(), sub.uuid).criteria_version == old.uuid


def test_a_task_without_published_criteria_cannot_be_assessed():
    env = attempt_setup()
    sub = submission_of(env)

    with pytest.raises(Conflict):
        commands.start_run(service(), sub.uuid)

    assert AssessmentRun.objects.count() == 0


def test_the_run_cannot_start_while_the_assessment_is_off(settings):
    _, _, sub = ready()
    settings.ASSESSMENT_ENABLED = False

    with pytest.raises(Unavailable):
        commands.start_run(service(), sub.uuid)


def test_an_unknown_submission_is_not_found():
    with pytest.raises(NotFound):
        commands.start_run(service(), uuid4())


@pytest.mark.parametrize("who", ["student", "guest", "other_teacher", "admin"])
def test_others_cannot_start_a_run(who):
    env, _, sub = ready()
    people = {
        "student": env.student,
        "guest": guest(),
        "other_teacher": make_teacher(make_offering()),
        "admin": actor("admin"),
    }

    with pytest.raises(Forbidden):
        commands.start_run(people[who], sub.uuid)

    assert AssessmentRun.objects.count() == 0


# решение 7 паспорта
def test_a_teacher_cannot_restart_while_a_run_is_active():
    env, _, sub = ready()
    commands.start_run(service(), sub.uuid)

    with pytest.raises(Conflict):
        commands.start_run(env.teacher, sub.uuid)


def test_a_teacher_restarts_after_a_completed_run_with_the_next_number():
    env, _, sub = ready()
    first = commands.start_run(service(), sub.uuid)
    commands.record_result(service(), first.uuid, outcomes())

    second = commands.start_run(env.teacher, sub.uuid)

    assert (second.number, second.status) == (2, "queued")


def test_a_teacher_restarts_after_a_technical_failure_with_the_next_number():
    env, _, sub = ready()
    first = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), first.uuid, "runner_unavailable")

    assert commands.start_run(env.teacher, sub.uuid).number == 2


# AC-010-09: событие, по которому процесс исполняет перезапуск
def test_a_teacher_restart_publishes_one_event_for_the_new_run():
    env, _, sub = ready()
    first = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), first.uuid, "runner_unavailable")

    second = commands.start_run(env.teacher, sub.uuid)

    event = OutboxMessage.objects.get(type="AssessmentRunRequested")
    assert event.payload["submission"] == str(sub.uuid)
    assert (event.payload["run"], event.payload["number"]) == (str(second.uuid), 2)


def test_service_starts_publish_nothing():
    _, _, sub = ready()

    commands.start_run(service(), sub.uuid)
    commands.start_run(service(), sub.uuid)

    assert not OutboxMessage.objects.filter(type="AssessmentRunRequested").exists()


def test_a_refused_restart_publishes_nothing():
    env, _, sub = ready()
    commands.start_run(service(), sub.uuid)

    with pytest.raises(Conflict):
        commands.start_run(env.teacher, sub.uuid)

    assert not OutboxMessage.objects.filter(type="AssessmentRunRequested").exists()
