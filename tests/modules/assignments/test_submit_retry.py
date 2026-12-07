from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from submit_support import hours, set_due

from modules.assignments import commands
from modules.assignments.exceptions import Conflict, TooLate
from modules.assignments.models import Attempt
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def failed_attempt(reason="submit_failed"):
    """Попытка, чья отправка окончательно не удалась: открыта, время первого запроса сохранено."""
    env = attempt_setup()
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 1", None)
    op = commands.accept_submit(env.student, ref.uuid, 1, "key-1")
    commands.fail_submit(service(), op.uuid, reason)
    return env, ref


def long_ago(ref):
    """Первый запрос был два часа назад: имитация срока, истёкшего после него."""
    Attempt.objects.filter(uuid=ref.uuid).exclude(submit_accepted_at=None).update(submit_accepted_at=hours(-2))


def retry(env, ref, revision=1):
    return commands.accept_submit(env.student, ref.uuid, revision, uuid4().hex)


# F-SUB-08, AC-009-20
def test_a_new_request_after_a_platform_failure_counts_from_the_first_accepted_request():
    env, ref = failed_attempt()
    long_ago(ref)
    set_due(env, hours(-1))
    first = Attempt.objects.get(uuid=ref.uuid).submit_accepted_at

    retry(env, ref)

    row = Attempt.objects.get(uuid=ref.uuid)
    assert (row.status, row.submit_accepted_at) == ("submitting", first)


def test_the_first_request_time_is_kept_even_when_the_retry_comes_in_time():
    env, ref = failed_attempt()
    first = Attempt.objects.get(uuid=ref.uuid).submit_accepted_at
    set_due(env, hours(1))

    retry(env, ref)

    assert Attempt.objects.get(uuid=ref.uuid).submit_accepted_at == first


def test_the_first_request_time_decides_when_it_was_already_late():
    env, ref = failed_attempt()
    set_due(env, hours(-1))

    with pytest.raises(TooLate):
        retry(env, ref)

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"


# F-SUB-08, AC-009-21
def test_a_changed_draft_after_a_failure_starts_the_time_from_the_new_request():
    env, ref = failed_attempt()
    long_ago(ref)
    set_due(env, hours(-1))
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 2", 1)

    with pytest.raises(TooLate):
        retry(env, ref, revision=2)

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"


def test_a_changed_draft_in_time_takes_the_new_request_time():
    env, ref = failed_attempt()
    long_ago(ref)
    old = Attempt.objects.get(uuid=ref.uuid).submit_accepted_at
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 2", 1)

    retry(env, ref, revision=2)

    assert Attempt.objects.get(uuid=ref.uuid).submit_accepted_at > old


# F-SUB-08: отказ из-за базы студента не его вина платформы
def test_a_refusal_caused_by_the_student_database_does_not_keep_the_request_time():
    env, ref = failed_attempt("snapshot_refused")
    set_due(env, hours(-1))

    row = Attempt.objects.get(uuid=ref.uuid)
    assert (row.submit_accepted_at, row.submit_content_hash) == (None, "")
    with pytest.raises(TooLate):
        retry(env, ref)


# F-SUB-08: воркер ещё не пометил операцию проваленной, а студент уже повторяет запрос
def test_the_key_of_a_given_up_submission_is_refused_while_its_operation_is_still_running():
    env, ref = failed_attempt()

    with pytest.raises(Conflict):
        commands.accept_submit(env.student, ref.uuid, 1, "key-1")

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
