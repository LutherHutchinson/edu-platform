"""WORK-M1B-004, срез 5: страница проекта студента, критерии P1-P7, P9, P10"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from course_support import enroll, make_offering, make_student, make_teacher
from people import actor, make_user
from project_support import setup, topic
from web import get, post, signed_in

from modules.audit.models import AuditEvent
from modules.courses.models import Enrollment
from modules.environments import queries as environments
from modules.environments.models import Environment, Snapshot, Workspace
from modules.projects import commands, queries
from modules.projects.models import Project, ProjectCheckpoint, StageClosure, StageSubmission

pytestmark = pytest.mark.django_db

DUE = datetime(2027, 6, 1, tzinfo=UTC)


def base(offering):
    return f"/my/courses/{offering.uuid}/project"


def opened():
    offering, teacher, student = setup()
    project = commands.open_project(student, offering.uuid)
    return offering, teacher, student, project


def test_the_page_needs_a_session():
    offering, _, _ = setup()

    resp = get(signed_in(), base(offering))

    assert resp.status_code == 302 and "login" in resp["Location"]


def test_get_creates_nothing_and_offers_to_start():
    offering, _, student = setup()

    resp = get(signed_in(student), base(offering))

    assert resp.status_code == 200 and "Начать проект" in resp.content.decode()
    assert Project.objects.count() == 0


def test_open_creates_one_project_and_repeats_are_harmless():
    offering, _, student = setup()
    client = signed_in(student)

    first = post(client, base(offering) + "/open")
    again = post(client, base(offering) + "/open")

    assert first.status_code == again.status_code == 302 and first["Location"] == base(offering)
    assert Project.objects.count() == 1


def test_a_stranger_a_teacher_and_a_withdrawn_student_are_refused():
    offering, teacher, student = setup()
    withdrawn = enroll(offering, teacher)
    Enrollment.objects.filter(user_id=withdrawn.user_uuid).update(status="withdrawn")
    for who, read in (
        (actor(user=make_user().uuid), 404),
        (teacher, 403),
        (make_student(), 404),
        (withdrawn, 404),
    ):
        client = signed_in(who)
        assert get(client, base(offering)).status_code == read
        # действие не отличает не студента от не записанного: оба получают 404
        assert post(client, base(offering) + "/open").status_code == 404
    assert Project.objects.count() == 0


def test_the_student_sees_the_topics_and_stages_of_their_offering_and_nothing_foreign():
    offering, teacher, student, project = opened()
    topic(teacher, offering, "Интернет-магазин")
    commands.add_stage(teacher, offering.uuid, 1, "Проектирование", DUE)
    other = enroll(offering, teacher)
    commands.open_project(other, offering.uuid)
    alien = make_offering(1)
    topic(make_teacher(alien), alien, "Чужая тема")

    html = get(signed_in(student), base(offering)).content.decode()

    assert "Интернет-магазин" in html and "Проектирование" in html
    assert "Чужая тема" not in html


def test_the_student_chooses_a_topic_until_it_is_confirmed():
    offering, teacher, student, project = opened()
    first, second = topic(teacher, offering, "Первая"), topic(teacher, offering, "Вторая")
    client = signed_in(student)

    ok = post(client, base(offering) + "/topic", {"topic": str(first.uuid)})
    queries_ref = queries.my_project(student, offering.uuid)
    commands.confirm_topic(teacher, project.uuid)
    late = post(client, base(offering) + "/topic", {"topic": str(second.uuid)})

    assert ok.status_code == 302 and queries_ref.topic == first.uuid
    assert late.status_code == 409 and queries.my_project(student, offering.uuid).topic == first.uuid


@pytest.mark.parametrize("value", ["", "x", "00000000-0000-0000-0000-000000000000"])
def test_a_bad_or_foreign_topic_is_refused(value):
    offering, teacher, student, _ = opened()
    alien = make_offering(1)
    foreign = topic(make_teacher(alien), alien, "Чужая")

    resp = post(signed_in(student), base(offering) + "/topic", {"topic": value or str(foreign.uuid)})

    assert resp.status_code in (404, 422)
    assert queries.my_project(student, offering.uuid).topic is None


def test_the_context_is_shown_but_cannot_be_changed_from_the_page():
    offering, teacher, student, project = opened()
    commands.assign_context(teacher, project.uuid, "apk", "договорённость")

    html = get(signed_in(student), base(offering)).content.decode()

    assert "АПК" in html and 'name="context"' not in html
    assert post(signed_in(student), base(offering) + "/context", {"context": "digital_services"}).status_code == 404


@pytest.mark.parametrize("field", ["engine", "engine_version", "version", "db", "db_name", "database"])
def test_the_environment_form_refuses_and_records_a_substitution(field):
    offering, _, student, project = opened()

    resp = post(signed_in(student), base(offering) + "/environment", {field: "sqlite\x00"})

    assert resp.status_code == 422
    assert 'role="alert"' in resp.content.decode() and "sqlite" not in resp.content.decode()
    assert not Workspace.objects.exists()
    event = AuditEvent.objects.get(action="project.environment_substitution_refused")
    assert (event.actor_uuid, event.object_uuid, event.data) == (student.user_uuid, project.uuid, {"fields": [field]})


def test_a_withdrawn_student_leaves_no_trace_of_a_substitution():
    offering, _, student, _ = opened()
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")

    resp = post(signed_in(student), base(offering) + "/environment", {"engine": "sqlite"})

    assert resp.status_code == 404
    assert not AuditEvent.objects.filter(action="project.environment_substitution_refused").exists()


def test_the_environment_form_opens_the_pinned_engine():
    offering, _, student, project = opened()

    resp = post(signed_in(student), base(offering) + "/environment")

    assert resp.status_code == 302
    ws = Workspace.objects.get()
    assert (ws.kind, ws.scope_uuid) == ("project", project.uuid)
    assert environments.find_project(student, project.uuid).engine == "postgresql"
    assert 'name="engine"' not in get(signed_in(student), base(offering)).content.decode()


def test_forms_for_the_database_wait_until_it_is_ready():
    offering, teacher, student, project = opened()
    commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    client = signed_in(student)
    post(client, base(offering) + "/environment")

    html = get(client, base(offering)).content.decode()

    assert "Готовится" in html and "/checkpoints" not in html and "/submit" not in html


def test_the_typed_label_and_note_survive_a_refusal():
    offering, teacher, student, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    client = signed_in(student)
    post(client, base(offering) + "/environment")
    Environment.objects.update(status="ready")

    label = post(client, base(offering) + "/checkpoints", {"label": "x" * 101})
    note = post(client, base(offering) + f"/stages/{stage.uuid}/submit", {"note": "x" * 2001})

    assert label.status_code == note.status_code == 422
    assert "x" * 101 in label.content.decode() or "maxlength" in label.content.decode()
    assert "x" * 2001 in note.content.decode()


def test_other_students_texts_do_not_reach_the_page():
    offering, teacher, student, _ = opened()
    other = enroll(offering, teacher)
    other_project = commands.open_project(other, offering.uuid)
    t = topic(teacher, offering, "Тема соседа")
    commands.choose_topic(other, other_project.uuid, t.uuid)
    commands.assign_context(teacher, other_project.uuid, "digital_services", "секретная причина соседа")

    html = get(signed_in(student), base(offering)).content.decode()

    assert "секретная причина соседа" not in html and "Цифровые сервисы" not in html


def test_user_texts_are_escaped():
    offering, teacher, student, _ = opened()
    topic(teacher, offering, "<script>alert(1)</script>")
    commands.add_stage(teacher, offering.uuid, 1, "<b>этап</b>", DUE)

    html = get(signed_in(student), base(offering)).content.decode()

    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html and "<b>этап</b>" not in html


@pytest.mark.parametrize(
    "tail",
    ["/open", "/topic", "/environment", "/checkpoints", f"/checkpoints/{uuid4()}/restore", f"/stages/{uuid4()}/submit"],
)
def test_actions_are_post_only_and_the_page_is_get_only(tail):
    offering, _, student, _ = opened()
    client = signed_in(student)

    assert get(client, base(offering) + tail).status_code == 405
    assert post(client, base(offering)).status_code == 405


@pytest.mark.usefixtures("clean_cluster")
def test_checkpoints_restore_and_a_stage_submission_through_the_page():
    offering, teacher, student, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    client = signed_in(student)
    post(client, base(offering) + "/environment")
    env = environments.find_project(student, project.uuid)
    run_provision(env, env.generation)

    bad = post(client, base(offering) + "/checkpoints", {"label": " "})
    good = post(client, base(offering) + "/checkpoints", {"label": "до миграции"})
    point = ProjectCheckpoint.objects.get()
    restore = post(client, base(offering) + f"/checkpoints/{point.uuid}/restore")
    during = post(client, base(offering) + f"/stages/{stage.uuid}/submit", {"note": "x"})

    assert bad.status_code == 422 and good.status_code == 302 and restore.status_code == 302
    assert environments.find_project(student, project.uuid).generation == 2
    assert during.status_code == 409 and StageSubmission.objects.count() == 0
    assert "до миграции" in get(client, base(offering)).content.decode()


@pytest.mark.usefixtures("clean_cluster")
def test_a_damaged_point_is_named_and_the_database_stays():
    offering, _, student, project = opened()
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    point = commands.create_checkpoint(student, project.uuid, "точка")
    Snapshot.objects.update(checksum="0" * 64)

    resp = post(signed_in(student), base(offering) + f"/checkpoints/{point.uuid}/restore")

    assert resp.status_code == 409 and "повреждена" in resp.content.decode()
    assert environments.find_project(student, project.uuid).generation == 1


@pytest.mark.usefixtures("clean_cluster")
def test_a_submission_and_a_closed_stage_through_the_page():
    offering, teacher, student, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    client = signed_in(student)
    post(client, base(offering) + "/environment")
    env = environments.find_project(student, project.uuid)
    run_provision(env, env.generation)

    first = post(client, base(offering) + f"/stages/{stage.uuid}/submit", {"note": "<i>готово</i>"})
    again = post(client, base(offering) + f"/stages/{stage.uuid}/submit", {"note": "ещё"})
    commands.close_stage(teacher, project.uuid, stage.uuid)
    closed = post(client, base(offering) + f"/stages/{stage.uuid}/submit", {"note": "поздно"})

    assert first.status_code == again.status_code == 302 and closed.status_code == 302
    assert StageSubmission.objects.count() == 1 and StageClosure.objects.count() == 1
    html = get(client, base(offering)).content.decode()
    assert "&lt;i&gt;готово" in html and "Закрыт" in html


def test_a_submission_without_an_environment_is_refused_not_a_crash():
    offering, teacher, student, _ = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)

    resp = post(signed_in(student), base(offering) + f"/stages/{stage.uuid}/submit", {"note": "x"})

    assert resp.status_code == 404
    assert StageSubmission.objects.count() == 0
