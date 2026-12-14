"""Отправка при открытой транзакции (WORK-M1A-030, срез 3)."""

import time

import pytest
from cluster_support import clean_cluster, connect_as, db_of  # noqa: F401
from submit_support import accept, ready_attempt, run
from web import post, signed_in

from modules.assignments import commands
from modules.assignments.exceptions import SessionOpen
from modules.assignments.models import Attempt, Submission
from modules.environments import queries as environments
from modules.environments.exceptions import Unavailable
from modules.operations.models import Operation

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = settings.ASSESSMENT_ENABLED = True


def begin(box):
    conn = connect_as(db_of(box), autocommit=True)
    conn.execute("BEGIN")
    return conn


def attempt():
    return Attempt.objects.get()


# AC-009-22
def test_an_open_transaction_refuses_the_submission_and_stays_open():
    env, ref, box = ready_attempt()
    with begin(box) as conn:
        with pytest.raises(SessionOpen):
            accept(env, ref)

        assert conn.info.transaction_status.name == "INTRANS"
    assert attempt().status == "in_progress" and not Operation.objects.filter(kind="assignments.submit")


def test_the_page_tells_the_student_to_finish_the_transaction():
    env, ref, box = ready_attempt()
    url = f"/my/courses/{env.offering.uuid}/practices/{env.assignment.uuid}/submit"
    data = {"sql": "SELECT 2", "revision": "1", "attempt": str(ref.uuid), "submit_key": "k" * 32}

    with begin(box):
        res = post(signed_in(env.student), url, data)

    assert "Завершите транзакцию SQL перед отправкой" in res.content.decode()
    assert attempt().answers.get(slot="main").content == "SELECT 1"


# AC-009-22
def test_a_transaction_opened_after_acceptance_fails_the_submission_without_a_rollback():
    env, ref, box = ready_attempt()
    operation = accept(env, ref)
    with begin(box) as conn:
        time.sleep(1)

        run(operation)

        assert conn.info.transaction_status.name == "INTRANS"
        conn.execute("COMMIT")

    row = attempt()
    assert (row.status, row.submit_accepted_at) == ("in_progress", None)
    assert not Submission.objects.exists()
    assert not environments.get(env.student, box.uuid).frozen


def test_an_unreachable_cluster_does_not_cost_the_student_the_submission_time(monkeypatch):
    env, ref, _ = ready_attempt()

    def down(*args):
        raise Unavailable("cluster is down")

    monkeypatch.setattr(commands.environments, "has_open_transaction", down)

    accept(env, ref)

    assert attempt().status == "submitting"
