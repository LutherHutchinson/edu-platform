"""Отправка и статус проверки со страницы практики."""

from time import monotonic, sleep
from uuid import uuid4

import pytest
from assessment_support import published, service, submission_of
from assignment_support import attempt_setup
from cluster_support import clean_cluster  # noqa: F401
from submit_support import ready_attempt
from web import get, post, signed_in
from worker_support import workers

from config.celery import app
from modules.assessment import commands as assessment
from modules.assessment.models import AssessmentRun
from modules.assignments import commands
from modules.assignments.models import Attempt, AttemptAnswer, Submission
from modules.environments.contracts import READY
from modules.environments.models import Environment
from modules.operations import worker
from modules.operations.models import Operation, OutboxMessage
from modules.operations.tasks import relay_events
from workflows import assessment as assessment_workflow


@pytest.fixture
def practice(settings, db):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    attempt = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    Environment.objects.filter(uuid=attempt.environment_uuid).update(status=READY)
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}"
    return env, attempt, page


def test_sends_current_sql_once_and_restores_pending_status_on_refresh(practice):
    env, attempt, page = practice
    client = signed_in(env.student)
    assert f'hx-post="{page}/submit"' in get(client, page).content.decode()
    data = {"sql": "SELECT 42", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    first = post(client, page + "/submit", data)
    replay = post(client, page + "/submit", data)

    assert first["HX-Refresh"] == replay["HX-Refresh"] == "true"
    assert AttemptAnswer.objects.get().content == "SELECT 42"
    assert Attempt.objects.get().status == "submitting"
    assert Operation.objects.filter(kind="assignments.submit").count() == 1

    changed = post(client, page + "/submit", data | {"sql": "SELECT 43"})
    assert "Содержимое отправки изменилось" in changed.content.decode()
    assert AttemptAnswer.objects.get().content == "SELECT 42"
    assert "Отправляется" in get(client, page).content.decode()
    assert "Отправляется" in get(client, page + "/submission").content.decode()


def test_stale_form_cannot_overwrite_saved_sql(practice):
    env, attempt, page = practice
    commands.save_answer(env.student, attempt.uuid, "sql", "SELECT 1", None)
    data = {"sql": "SELECT 2", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    response = post(signed_in(env.student), page + "/submit", data)

    assert "изменён в другой вкладке" in response.content.decode()
    assert AttemptAnswer.objects.get().content == "SELECT 1"
    assert Attempt.objects.get().submit_operation is None


def test_disabled_submission_does_not_save_sql(practice, settings):
    env, attempt, page = practice
    settings.ASSESSMENT_ENABLED = False
    client = signed_in(env.student)
    data = {"sql": "SELECT 42", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    assert page + "/submit" not in get(client, page).content.decode()
    response = post(client, page + "/submit", data)

    assert "Отправка работы на проверку пока не включена" in response.content.decode()
    assert not AttemptAnswer.objects.exists()
    assert Attempt.objects.get().submit_operation is None


def test_submission_and_status_are_scoped_to_the_student(practice):
    _, attempt, page = practice
    stranger = signed_in(attempt_setup().student)
    data = {"sql": "SELECT 42", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    assert post(stranger, page + "/submit", data).status_code == 404
    assert get(stranger, page + "/submission").status_code == 404


def test_submission_requires_csrf(practice):
    env, attempt, page = practice
    data = {"sql": "SELECT 42", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    assert post(signed_in(env.student, enforce_csrf_checks=True), page + "/submit", data).status_code == 403
    assert not AttemptAnswer.objects.exists()


@pytest.mark.django_db
def test_unpublished_criteria_stop_status_polling_until_published(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    assessment_workflow.register()
    assessment_workflow.on_accepted(uuid4(), {"submission": str(sub.uuid)})
    op = Operation.objects.get(kind=assessment_workflow.KIND)
    worker.execute(op.uuid)
    op.refresh_from_db()
    assert op.status == "unknown"
    assert not AssessmentRun.objects.filter(submission=sub.uuid).exists()

    client = signed_in(env.student)
    status = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"
    html = get(client, status).content.decode()
    assert "Проверка пока недоступна" in html
    assert "Ожидает проверки" not in html and "hx-trigger" not in html

    published(env)
    html = get(client, status).content.decode()
    assert "Ожидает проверки" in html and 'hx-trigger="every 2s"' in html


@pytest.mark.django_db
def test_technical_failure_is_shown_without_a_zero(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "internal_error")
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"

    response = get(signed_in(env.student), page)
    html = response.content.decode()

    assert "Технический сбой проверки" in html
    assert "Оценка за попытку" not in html and "Зачётная оценка" not in html
    assert "internal_error" not in html and "hx-trigger" not in html


@pytest.mark.usefixtures("committed", "clean_cluster")
def test_submission_reaches_real_workers_and_shows_only_public_result(settings, serve, django_db_blocker):
    settings.SUBMIT_WITH_DB_ENABLED = True
    settings.ASSESSMENT_ENABLED = True
    serve()
    assessment_workflow.register()
    app.control.purge()
    env, attempt, _ = ready_attempt(answers=())
    published(env)
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}"
    client = signed_in(env.student)
    data = {"sql": "SELECT 42", "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    try:
        assert post(client, page + "/submit", data)["HX-Refresh"] == "true"
        with workers(1, django_db_blocker):
            deadline = monotonic() + 40
            while not AssessmentRun.objects.filter(status="completed").exists():
                if OutboxMessage.objects.filter(type="SubmissionAccepted", published_at__isnull=True).exists():
                    relay_events.delay()
                assert monotonic() < deadline, list(Operation.objects.values_list("kind", "status", "error_code"))
                sleep(0.25)

        accepted = Submission.objects.get(attempt__uuid=attempt.uuid)
        assert accepted.artifacts.get(kind="code").manifest_entry["slots"] == {"sql": "SELECT 42"}
        response = get(client, page + "/submission?sending=1")
        assert response["HX-Refresh"] == "true"
        html = get(client, page).content.decode()
        assert "Проверка завершена" in html and "Критерий count" in html
        assert "Оценка за попытку" in html and "Зачётная оценка" in html
        assert "SELECT 1 AS count" not in html and "SELECT 1 AS sum" not in html
    finally:
        app.control.purge()


@pytest.mark.parametrize("sql", ["", " \r\n\t "])
def test_empty_sql_is_not_submitted(practice, sql):
    env, attempt, page = practice
    data = {"sql": sql, "revision": "", "attempt": str(attempt.uuid), "submit_key": str(uuid4())}

    response = post(signed_in(env.student), page + "/submit", data)

    assert "Введите запрос" in response.content.decode()
    assert not AttemptAnswer.objects.exists()
    assert Attempt.objects.get().status == "in_progress"
    assert not Operation.objects.filter(kind="assignments.submit").exists()


def test_submit_button_asks_for_confirmation(practice):
    env, _, page = practice

    html = get(signed_in(env.student), page).content.decode()

    assert 'hx-confirm="Отправить работу на проверку?' in html
