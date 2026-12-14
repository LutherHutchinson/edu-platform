"""Сброс учебной базы со страницы практики (WORK-M1A-028)."""

import pytest
from assignment_support import attempt_setup, open_assignment, publish
from cluster_support import clean_cluster, run_provision  # noqa: F401
from env_support import make_template
from submit_support import accept, hours, run, set_due
from web import get, post, signed_in

from modules.assignments import commands as attempts
from modules.assignments.models import Attempt, Submission
from modules.audit.models import AuditEvent
from modules.environments import queries as environments
from modules.environments.contracts import READY
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db

DEDUCTION = {"percent_per_day": 10, "max_penalty": 50}


@pytest.fixture
def env():
    stage = attempt_setup()
    attempts.start_attempt(stage.student, stage.offering.uuid, stage.assignment.uuid)
    Environment.objects.update(status=READY)
    return stage


def url(env, tail="", assignment=None):
    return f"/my/courses/{env.offering.uuid}/practices/{(assignment or env.assignment).uuid}{tail}"


def reset(env, generation=1, who=None, assignment=None, **data):
    client = signed_in(who or env.student)
    return post(client, url(env, "/reset", assignment), {"generation": generation, **data})


def generations():
    return list(EnvironmentGeneration.objects.order_by("number").values_list("number", "restored_from"))


def test_the_page_offers_a_reset_with_a_confirmation(env):
    html = get(signed_in(env.student), url(env)).content.decode()

    assert f'action="{url(env, "/reset")}"' in html
    assert "<details" in html and "Все изменения в базе будут потеряны" in html
    assert 'name="generation" value="1"' in html


def test_a_reset_makes_a_new_database_from_the_template(env):
    res = reset(env)

    assert res["Location"] == url(env)
    assert generations() == [(1, None), (2, None)]
    assert Environment.objects.get().status == "resetting"
    assert AuditEvent.objects.filter(action="environment.reset").count() == 1
    assert "Готовим учебную базу" in get(signed_in(env.student), url(env)).content.decode()


def test_a_second_press_does_not_reset_again(env):
    reset(env)
    Environment.objects.update(status=READY)

    res = reset(env)

    assert res.status_code == 409
    assert len(generations()) == 2


@pytest.mark.parametrize("generation", ["", "x", "0", "99999999999999999999"])
def test_a_broken_form_resets_nothing(env, generation):
    assert reset(env, generation).status_code == 409
    assert len(generations()) == 1


def test_a_foreign_or_guest_reset_changes_nothing(env):
    assert reset(env, who=attempt_setup().student).status_code == 404
    guest = post(signed_in(), url(env, "/reset"), {"generation": 1})
    assert guest["Location"] == "/login"
    assert get(signed_in(env.student), url(env, "/reset")).status_code == 405
    assert len(generations()) == 1


def test_a_reset_after_the_deadline_asks_before_dropping_the_kept_time(env):
    set_due(env, hours(-1))
    Attempt.objects.update(submit_accepted_at=hours(-2), submit_content_hash="0" * 64)

    warned = reset(env)

    assert warned.status_code == 409 and 'name="confirm_late" value="never"' in warned.content.decode()
    assert len(generations()) == 1 and Attempt.objects.get().submit_accepted_at is not None

    reset(env, confirm_late="never")

    assert len(generations()) == 2 and Attempt.objects.get().submit_accepted_at is None


def test_a_reset_needs_the_csrf_token(env):
    client = signed_in(env.student, enforce_csrf_checks=True)

    assert post(client, url(env, "/reset"), {"generation": 1}).status_code == 403
    assert len(generations()) == 1


def test_a_late_reset_with_a_policy_warns_about_the_later_time(env):
    set_due(env, hours(-1))
    attempts.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, "deduction", DEDUCTION, None)
    Attempt.objects.update(submit_accepted_at=hours(-2), submit_content_hash="0" * 64)

    warned = reset(env).content.decode()

    assert 'name="confirm_late" value="later"' in warned and "считаться сданной позже" in warned
    assert len(generations()) == 1


def test_a_failed_database_can_be_reset(env):
    Environment.objects.update(status="failed")

    assert reset(env).status_code == 302
    assert len(generations()) == 2


@pytest.fixture
def series(clean_cluster, settings):  # noqa: F811
    """Два задания серии с общей настоящей базой, начата попытка по первому."""
    settings.SUBMIT_WITH_DB_ENABLED = settings.ASSESSMENT_ENABLED = True
    stage, template = attempt_setup(), make_template("CREATE TABLE t (id int)")
    group = attempts.create_series(stage.author, stage.course.uuid, "Серия")
    stage.items = [
        attempts.create_assignment(stage.author, stage.course.uuid, group.uuid, n, f"s{n}", "graded") for n in (1, 2)
    ]
    for item in stage.items:
        publish(stage.author, item, template)
        open_assignment(stage.teacher, stage.offering, item)
    stage.ref = attempts.start_attempt(stage.student, stage.offering.uuid, stage.items[0].uuid)
    run_provision(environments.get(stage.student, stage.ref.environment_uuid), 1)
    return stage


def send_work(stage, ref, key):
    attempts.save_answer(stage.student, ref.uuid, "sql", "SELECT 1", None)
    accept(stage, ref, key=key)
    run(Operation.objects.filter(kind="assignments.submit").latest("created_at"))


def page(stage, item):
    return get(signed_in(stage.student), url(stage, assignment=item)).content.decode()


def second_attempt(stage):
    attempts.start_attempt(stage.student, stage.offering.uuid, stage.items[1].uuid)
    return stage.items[1]


def restored_from():
    return EnvironmentGeneration.objects.order_by("number").last().restored_from


def test_a_series_is_reset_to_the_last_accepted_submission(series):
    send_work(series, series.ref, "key-1")
    again = attempts.start_attempt(series.student, series.offering.uuid, series.items[0].uuid)
    send_work(series, again, "key-2")
    item = second_attempt(series)
    latest = Submission.objects.order_by("accepted_at").last().artifacts.get(kind="db_snapshot")

    assert "вернётся к последней отправленной работе" in page(series, item)
    reset(series, assignment=item)

    assert Submission.objects.count() == 2
    assert str(restored_from().uuid) == latest.manifest_entry["snapshot"]


def test_a_series_snapshot_that_would_not_fit_the_quota_is_replaced_and_said(series, settings):
    send_work(series, series.ref, "key-1")
    item = second_attempt(series)
    # восстановленная копия бывает чуть больше снимка, поэтому впритык к квоте тоже не годится
    settings.LEARNING_DB_QUOTA = Snapshot.objects.get(status="ready").size + 1024

    assert "вернётся к начальному состоянию" in page(series, item)
    reset(series, assignment=item)

    assert len(generations()) == 2 and restored_from() is None


def test_a_database_is_not_reset_while_a_work_with_it_is_being_sent(series):
    attempts.save_answer(series.student, series.ref.uuid, "sql", "SELECT 1", None)
    accept(series, series.ref)
    item = second_attempt(series)

    res = reset(series, assignment=item)

    assert res.status_code == 409 and "отправляется" in res.content.decode()
    assert len(generations()) == 1
