"""Отправка и статус проверки со страницы практики."""

from decimal import Decimal
from time import monotonic, sleep
from uuid import uuid4

import pytest
from assessment_support import outcomes, published, service, submission_of
from assignment_support import attempt_setup
from cluster_support import clean_cluster  # noqa: F401
from concurrency import together
from submit_support import ready_attempt
from web import get, post, signed_in
from worker_support import workers

from config.celery import app
from modules.assessment import commands as assessment
from modules.assessment import queries
from modules.assessment.models import AssessmentRun
from modules.assignments import commands
from modules.assignments.exceptions import AttemptsExhausted, Conflict, NotFound, TooLate
from modules.assignments.models import Attempt, AttemptAnswer, Submission
from modules.environments.contracts import READY
from modules.environments.models import Environment
from modules.operations import worker
from modules.operations.models import Operation, OutboxMessage
from modules.operations.tasks import relay_events
from workflows import assessment as assessment_workflow
from workflows import practice as practices
from workflows.views import SUBMIT_REFUSALS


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
def test_submission_reaches_real_workers_and_shows_only_public_result(settings, serve, django_db_blocker, monkeypatch):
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


def _form(attempt, sql="SELECT 42", revision=""):
    return {"sql": sql, "revision": revision, "attempt": str(attempt.uuid), "submit_key": str(uuid4())}


def test_teacher_cannot_open_or_send_a_students_submission(practice):
    env, attempt, page = practice
    teacher = signed_in(env.teacher)

    assert post(teacher, page + "/submit", _form(attempt)).status_code == 404
    assert get(teacher, page + "/submission").status_code == 404
    assert not AttemptAnswer.objects.exists()


def test_form_with_another_attempt_is_refused(practice):
    env, _, page = practice
    other = attempt_setup()
    foreign = commands.start_attempt(other.student, other.offering.uuid, other.assignment.uuid)

    response = post(signed_in(env.student), page + "/submit", _form(foreign))

    assert SUBMIT_REFUSALS["conflict"] in response.content.decode()
    assert not AttemptAnswer.objects.exists()


def test_submission_needs_the_database_flag_too(practice, settings):
    env, attempt, page = practice
    settings.SUBMIT_WITH_DB_ENABLED = False

    response = post(signed_in(env.student), page + "/submit", _form(attempt))

    assert SUBMIT_REFUSALS["unavailable"] in response.content.decode()
    assert not AttemptAnswer.objects.exists()


@pytest.mark.parametrize("error", [TooLate, AttemptsExhausted])
def test_refusals_of_the_submission_are_explained(practice, monkeypatch, error):
    env, attempt, page = practice

    def refuse(*args):
        raise error("refused")

    monkeypatch.setattr(practices, "submit", refuse)
    response = post(signed_in(env.student), page + "/submit", _form(attempt))

    assert SUBMIT_REFUSALS[error.code] in response.content.decode()


def test_after_a_failed_submission_the_student_can_send_again_with_a_new_key(practice):
    env, attempt, page = practice
    client = signed_in(env.student)
    post(client, page + "/submit", _form(attempt))
    first = Attempt.objects.get().submit_operation
    commands.fail_submit(service(), first, "submit_failed")

    html = get(client, page).content.decode()
    assert "Работу не удалось отправить" in html and f'hx-post="{page}/submit"' in html
    revision = str(AttemptAnswer.objects.get().revision)
    response = post(client, page + "/submit", _form(attempt, revision=revision))

    assert response["HX-Refresh"] == "true"
    row = Attempt.objects.get()
    assert row.status == "submitting" and row.submit_operation != first


@pytest.mark.django_db
def test_published_criteria_are_visible_only_through_an_accessible_submission():
    env = attempt_setup()
    sub = submission_of(env)

    assert queries.has_published_criteria(env.student, sub.uuid) is False
    published(env)
    assert queries.has_published_criteria(env.student, sub.uuid) is True
    assert queries.has_published_criteria(service(), sub.uuid) is True
    with pytest.raises(NotFound):
        queries.has_published_criteria(attempt_setup().student, sub.uuid)


@pytest.mark.usefixtures("committed")
def test_autosave_racing_the_submission_never_changes_what_is_sent(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True
    env = attempt_setup()
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    Environment.objects.filter(uuid=ref.environment_uuid).update(status=READY)
    commands.save_answer(env.student, ref.uuid, "sql", "SELECT 1", None)
    calls = iter(
        [
            lambda: commands.submit_answer(env.student, ref.uuid, "sql", "SELECT 2", 1, "key-1"),
            lambda: commands.save_answer(env.student, ref.uuid, "sql", "SELECT 3", 1),
        ]
    )

    def act():
        try:
            next(calls)()
            return True
        except Conflict:
            return False

    assert sorted(together(act)) == [False, True]
    state = (AttemptAnswer.objects.get().content, Attempt.objects.get().status)
    assert state in (("SELECT 2", "submitting"), ("SELECT 3", "in_progress"))


@pytest.mark.django_db
def test_grade_given_without_a_check_is_shown_without_the_reason(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    assessment.grade_manually(env.teacher, sub.uuid, Decimal("9"), "служебная пометка")
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"

    html = get(signed_in(env.student), page).content.decode()

    assert "Проверено преподавателем" in html and "Оценка за попытку: 9,00" in html
    assert "Проверка завершена" not in html and "служебная пометка" not in html and "hx-trigger" not in html


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["failed", "queued", "corrected"])
def test_a_manual_grade_replaces_the_check_status_for_the_student(settings, state):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    if state == "queued":
        assessment.grade_manually(env.teacher, sub.uuid, Decimal("9"), "проверено вручную")
        assessment.start_run(service(), sub.uuid)
    else:
        run = assessment.start_run(service(), sub.uuid)
        if state == "failed":
            assessment.record_failure(service(), run.uuid, "internal_error")
            assessment.grade_manually(env.teacher, sub.uuid, Decimal("9"), "проверено вручную")
        else:
            auto = assessment.record_result(service(), run.uuid, outcomes(total=False))
            assessment.revise_grade(env.teacher, auto.uuid, Decimal("9"), "проверено вручную", 1)
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"

    html = get(signed_in(env.student), page).content.decode()

    assert "Проверено преподавателем" in html and "Оценка за попытку: 9,00" in html
    for stale in ("Технический сбой проверки", "Ожидает проверки", "Проверка завершена", "hx-trigger"):
        assert stale not in html


@pytest.mark.django_db
def test_a_version_mismatch_is_explained_to_the_student_without_the_internal_kind(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "engine_version_mismatch")
    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"

    html = get(signed_in(env.student), page).content.decode()

    assert "Технический сбой проверки" in html and "версия СУБД" in html
    assert "engine_version_mismatch" not in html
    assert "Оценка за попытку" not in html and "Зачётная оценка" not in html


@pytest.mark.django_db
def test_manual_grade_hides_version_mismatch_failure_on_student_page(settings):
    from modules.assignments import queries as assignment_queries

    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    sub = submission_of(env)
    Attempt.objects.filter(pk=sub.attempt_id).update(status="submitted")
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "engine_version_mismatch")
    assessment.grade_manually(env.teacher, sub.uuid, Decimal("8.00"), "Проверено вручную")

    attempt_view = assignment_queries.get_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    ctx = practices._submission(env.student, env.offering.uuid, env.assignment.uuid, attempt_view)
    assert ctx["manual"] is True and ctx["check_failed"] is False and ctx["failure_note"] == ""

    page = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submission"
    html = get(signed_in(env.student), page).content.decode()
    assert "Проверено преподавателем" in html and "Оценка за попытку: 8" in html
    assert "Технический сбой проверки" not in html and "версия СУБД" not in html
