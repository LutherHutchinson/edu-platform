"""WORK-M1B-004, срез 5: страницы преподавателя, критерии P1, P3, P7-P10"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from course_support import enroll, make_offering, make_teacher
from people import actor, make_user
from project_support import group_teacher, setup, topic
from web import get, post, signed_in

from modules.projects import commands, queries
from modules.projects.models import ProjectContextChange, ProjectStage, ProjectTopic, StageClosure

pytestmark = pytest.mark.django_db

DUE = datetime(2027, 6, 1, tzinfo=UTC)


def base(offering):
    return f"/teaching/{offering.uuid}/projects"


def card(offering, project):
    return f"{base(offering)}/{project.uuid}"


def opened():
    offering, teacher, student = setup()
    return offering, teacher, student, commands.open_project(student, offering.uuid)


def test_the_list_needs_a_session_and_the_teacher_role():
    offering, teacher, student, _ = opened()

    anonymous = get(signed_in(), base(offering))
    as_student = get(signed_in(student), base(offering))
    stranger = get(signed_in(actor(user=make_user().uuid)), base(offering))

    assert anonymous.status_code == 302 and "login" in anonymous["Location"]
    assert as_student.status_code == 403 and stranger.status_code == 403
    assert get(signed_in(teacher), base(offering)).status_code == 200


def test_the_list_shows_topics_stages_and_only_the_projects_of_the_area():
    offering, teacher, student, project = opened()
    topic(teacher, offering, "Интернет-магазин")
    commands.add_stage(teacher, offering.uuid, 1, "Проектирование", DUE)
    other = enroll(offering, teacher, group=1)
    commands.open_project(other, offering.uuid)

    whole = get(signed_in(teacher), base(offering)).content.decode()
    group = get(signed_in(group_teacher(offering, 0)), base(offering)).content.decode()

    assert "Интернет-магазин" in whole and "Проектирование" in whole
    assert whole.count(f"/{project.uuid}") >= 1 and whole.count("/projects/") >= 2
    assert group.count("/projects/") < whole.count("/projects/") and f"/{project.uuid}" in group


def test_a_teacher_of_another_offering_is_refused():
    offering, _, _, _ = opened()
    alien = make_teacher(make_offering(1))

    assert get(signed_in(alien), base(offering)).status_code == 404
    assert post(signed_in(alien), base(offering) + "/topics", {"title": "x"}).status_code == 404
    assert ProjectTopic.objects.count() == 0


def test_a_teacher_adds_a_topic_and_a_repeat_changes_nothing():
    offering, teacher, _, _ = opened()
    client = signed_in(teacher)

    first = post(client, base(offering) + "/topics", {"title": "Новая тема"})
    again = post(client, base(offering) + "/topics", {"title": "Новая тема"})
    empty = post(client, base(offering) + "/topics", {"title": "  "})

    assert first.status_code == again.status_code == 302
    assert empty.status_code == 422 and ProjectTopic.objects.count() == 1


def test_a_teacher_adds_a_stage_with_a_zone_aware_deadline():
    offering, teacher, _, _ = opened()
    client = signed_in(teacher)

    ok = post(client, base(offering) + "/stages", {"position": "1", "title": "Этап 1", "due_at": "2027-06-01T12:00"})
    dup = post(client, base(offering) + "/stages", {"position": "1", "title": "Другой", "due_at": ""})
    bad_position = post(client, base(offering) + "/stages", {"position": "x", "title": "Этап", "due_at": ""})
    bad_due = post(client, base(offering) + "/stages", {"position": "2", "title": "Этап", "due_at": "завтра"})
    free = post(client, base(offering) + "/stages", {"position": "3", "title": "Без срока", "due_at": ""})

    assert ok.status_code == free.status_code == 302 and dup.status_code == 409
    assert bad_position.status_code == bad_due.status_code == 422
    assert ProjectStage.objects.get(position=1).due_at.tzinfo is not None
    assert ProjectStage.objects.count() == 2


def test_the_card_shows_the_project_and_refuses_foreign_ones():
    offering, teacher, student, project = opened()
    other = make_offering(1)
    foreign_teacher = make_teacher(other)

    assert get(signed_in(teacher), card(offering, project)).status_code == 200
    for client, path in (
        (signed_in(group_teacher(offering, 1)), card(offering, project)),
        (signed_in(teacher), f"{base(offering)}/{uuid4()}"),
        (signed_in(foreign_teacher), card(other, project)),
        (signed_in(foreign_teacher), card(offering, project)),
        (signed_in(teacher), card(other, project)),
    ):
        assert get(client, path).status_code == 404
    assert get(signed_in(student), card(offering, project)).status_code == 403


def test_confirming_the_topic_needs_a_chosen_topic():
    offering, teacher, student, project = opened()
    client = signed_in(teacher)

    early = post(client, card(offering, project) + "/confirm")
    commands.choose_topic(student, project.uuid, topic(teacher, offering).uuid)
    late = post(client, card(offering, project) + "/confirm")

    assert early.status_code == 422 and late.status_code == 302
    assert queries.my_project(student, offering.uuid).topic_confirmed is True


def test_the_context_needs_a_reason_and_a_new_value_and_is_kept_in_history():
    offering, teacher, student, project = opened()
    client = signed_in(teacher)
    url = card(offering, project) + "/context"

    no_reason = post(client, url, {"context": "apk", "reason": " "})
    bad = post(client, url, {"context": "other", "reason": "причина"})
    ok = post(client, url, {"context": "apk", "reason": "по согласованию"})
    same = post(client, url, {"context": "apk", "reason": "ещё раз"})

    assert no_reason.status_code == bad.status_code == same.status_code == 422
    assert ok.status_code == 302 and ProjectContextChange.objects.count() == 1
    html = get(client, card(offering, project)).content.decode()
    assert "по согласованию" in html and "АПК" in html
    assert queries.my_project(student, offering.uuid).context == "apk"


def test_a_teacher_closes_a_stage_once_and_the_student_cannot():
    offering, teacher, student, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    url = card(offering, project) + f"/stages/{stage.uuid}/close"

    denied = post(signed_in(student), url)
    first = post(signed_in(teacher), url)
    again = post(signed_in(teacher), url)

    assert denied.status_code == 403
    assert first.status_code == again.status_code == 302 and StageClosure.objects.count() == 1
    assert "Закрыт" in get(signed_in(teacher), card(offering, project)).content.decode()
    assert post(signed_in(teacher), card(offering, project) + f"/stages/{uuid4()}/close").status_code == 404


def test_the_card_tells_that_a_stage_was_closed_without_a_point():
    offering, teacher, _, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    client = signed_in(teacher)
    before = get(client, card(offering, project)).content.decode()

    post(client, card(offering, project) + f"/stages/{stage.uuid}/close")

    assert "сохранит контрольную точку" in before
    assert "Контрольная точка не сохранена" in get(client, card(offering, project)).content.decode()


@pytest.mark.usefixtures("clean_cluster")
def test_the_card_tells_that_a_point_was_saved_before_closing():
    offering, teacher, student, project = opened()
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    client = signed_in(teacher)

    post(client, card(offering, project) + f"/stages/{stage.uuid}/close")

    html = get(client, card(offering, project)).content.decode()
    assert "Сохранена контрольная точка" in html and "не сохранена" not in html
    assert "Перед закрытием этапа 1" in get(signed_in(student), f"/my/courses/{offering.uuid}/project").content.decode()


def test_user_texts_on_the_teacher_pages_are_escaped():
    offering, teacher, student, project = opened()
    t = topic(teacher, offering, "<script>x</script>")
    commands.choose_topic(student, project.uuid, t.uuid)
    commands.assign_context(teacher, project.uuid, "apk", "<b>причина</b>")

    for path in (base(offering), card(offering, project)):
        html = get(signed_in(teacher), path).content.decode()
        assert "<script>x" not in html and "<b>причина" not in html


@pytest.mark.parametrize("tail", ["/topics", "/stages"])
def test_actions_are_post_only(tail):
    offering, teacher, _, project = opened()
    client = signed_in(teacher)

    assert get(client, base(offering) + tail).status_code == 405
    assert post(client, base(offering)).status_code == 405
    assert get(client, card(offering, project) + "/confirm").status_code == 405


@pytest.mark.parametrize("due", ["0001-01-01T00:00", "9999-12-31T23:59", "1999-12-31T23:59"])
def test_an_absurd_deadline_is_refused_and_the_pages_keep_working(due):
    offering, teacher, _, project = opened()
    client = signed_in(teacher)

    resp = post(client, base(offering) + "/stages", {"position": "1", "title": "Этап", "due_at": due})

    assert resp.status_code == 422 and ProjectStage.objects.count() == 0
    assert get(client, base(offering)).status_code == 200 and get(client, card(offering, project)).status_code == 200


def test_a_taken_position_says_so_and_the_typed_stage_is_kept():
    offering, teacher, _, _ = opened()
    client = signed_in(teacher)
    post(client, base(offering) + "/stages", {"position": "1", "title": "Первый", "due_at": ""})

    resp = post(client, base(offering) + "/stages", {"position": "1", "title": "Мой этап", "due_at": ""})
    wrong = post(client, base(offering) + "/stages", {"position": "", "title": "Другой этап", "due_at": ""})

    assert resp.status_code == 409 and "порядк" in resp.content.decode()
    assert "Мой этап" in resp.content.decode() and "Другой этап" in wrong.content.decode()


def test_the_offering_in_the_address_must_hold_the_project():
    offering, teacher, student, project = opened()
    commands.choose_topic(student, project.uuid, topic(teacher, offering).uuid)
    second = make_offering(1)
    mixed = make_teacher(second)
    stage = commands.add_stage(teacher, offering.uuid, 1, "Этап", DUE)

    for tail in ("/confirm", "/context", f"/stages/{stage.uuid}/close"):
        resp = post(signed_in(teacher), f"{base(second)}/{project.uuid}{tail}", {"context": "apk", "reason": "x"})
        assert resp.status_code == 404
    assert mixed is not None
    assert queries.my_project(student, offering.uuid).topic_confirmed is False and StageClosure.objects.count() == 0


@pytest.mark.parametrize("tail", ["/confirm", "/context"])
def test_card_actions_are_post_only(tail):
    offering, teacher, _, project = opened()

    assert get(signed_in(teacher), card(offering, project) + tail).status_code == 405
