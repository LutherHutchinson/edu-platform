"""Сброс учебной базы со страницы практики (WORK-M1A-028)."""

import pytest
from assignment_support import attempt_setup, open_assignment, publish
from cluster_support import clean_cluster, run_provision  # noqa: F401
from env_support import make_template
from submit_support import accept, hours, run, set_due
from web import get, post, signed_in

from modules.assignments import commands as attempts
from modules.assignments.models import Attempt
from modules.audit.models import AuditEvent
from modules.environments import queries as environments
from modules.environments.contracts import READY
from modules.environments.models import Environment, EnvironmentGeneration
from modules.operations.models import Operation

pytestmark = pytest.mark.django_db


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


def test_a_series_is_reset_to_the_last_accepted_submission(clean_cluster, settings):  # noqa: F811
    settings.SUBMIT_WITH_DB_ENABLED = settings.ASSESSMENT_ENABLED = True
    env, template = attempt_setup(), make_template("CREATE TABLE t (id int)")
    series = attempts.create_series(env.author, env.course.uuid, "Серия")
    first, second = [
        attempts.create_assignment(env.author, env.course.uuid, series.uuid, n, f"s{n}", "graded") for n in (1, 2)
    ]
    for item in (first, second):
        publish(env.author, item, template)
        open_assignment(env.teacher, env.offering, item)
    ref = attempts.start_attempt(env.student, env.offering.uuid, first.uuid)
    run_provision(environments.get(env.student, ref.environment_uuid), 1)
    attempts.save_answer(env.student, ref.uuid, "sql", "SELECT 1", None)
    accept(env, ref)
    run(Operation.objects.get(kind="assignments.submit"))
    attempts.start_attempt(env.student, env.offering.uuid, second.uuid)

    reset(env, assignment=second)

    restored = EnvironmentGeneration.objects.order_by("number").last().restored_from
    assert restored is not None and restored.status == "ready"
