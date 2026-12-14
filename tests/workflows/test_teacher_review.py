"""Список отправок на странице преподавателя."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from assessment_support import outcomes, published, service, submission_of
from assignment_support import attempt_setup, new_assignment, open_assignment, publish
from course_support import enroll, make_offering, make_teacher
from web import get, signed_in

from modules.assessment import commands as assessment
from modules.assessment import queries as grades
from modules.assignments import queries as assignments
from modules.identity.models import User

pytestmark = pytest.mark.django_db


def path(env):
    return f"/teaching/{env.offering.uuid}/submissions"


def name(student):
    return User.objects.get(uuid=student.user_uuid).full_name


def test_teacher_sees_who_sent_what_and_when():
    env = attempt_setup()
    submission_of(env, late=True)

    html = get(signed_in(env.teacher), path(env)).content.decode()

    titles = assignments.assignment_titles(env.teacher, env.course.uuid, [env.assignment.uuid])
    assert name(env.student) in html and f"<td>{titles[env.assignment.uuid]}</td>" in html
    assert "с опозданием" in html and "MSK" in html


def test_group_teacher_does_not_see_other_groups():
    env = attempt_setup(count=2)
    open_assignment(env.teacher, env.offering, env.assignment, group=1)
    other = SimpleNamespace(**vars(env) | {"student": enroll(env.offering, env.teacher, group=1)})
    User.objects.filter(uuid=env.student.user_uuid).update(full_name="Свой Студент")
    User.objects.filter(uuid=other.student.user_uuid).update(full_name="Чужой Студент")
    submission_of(env)
    submission_of(other)
    first = make_teacher(env.offering, env.offering.group_uuids[0])

    html = get(signed_in(first), path(env)).content.decode()

    assert "Свой Студент" in html and "Чужой Студент" not in html


def test_empty_list_says_so():
    env = attempt_setup()

    assert "Отправленных работ пока нет" in get(signed_in(env.teacher), path(env)).content.decode()


# AC-010-06, 08
def test_refusals():
    env = attempt_setup()
    submission_of(env)

    assert get(signed_in(), path(env)).status_code == 302
    assert get(signed_in(env.student), path(env)).status_code == 403
    assert get(signed_in(env.teacher, mfa=False), path(env)).status_code == 403
    assert get(signed_in(make_teacher(make_offering())), path(env)).status_code == 404
    assert get(signed_in(env.teacher), path(env) + "?page=x").status_code == 404


def test_offering_page_leads_to_the_list():
    env = attempt_setup()

    html = get(signed_in(env.teacher), f"/teaching/{env.offering.uuid}").content.decode()

    assert f'class="quiet" href="{path(env)}"' in html


def row_of(html, sub):
    return next(row for row in html.split("<tr>") if str(sub.uuid) in row)


def test_list_shows_check_status_and_current_grade(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    published(env)
    done, failed, fresh = submission_of(env), submission_of(env), submission_of(env)
    run = assessment.start_run(service(), done.uuid)
    assessment.record_result(service(), run.uuid, outcomes(total=False))
    grade = grades.get_result(env.teacher, done.uuid).grade
    assessment.revise_grade(env.teacher, grade.uuid, Decimal("8"), "причина", 1)
    run = assessment.start_run(service(), failed.uuid)
    assessment.record_failure(service(), run.uuid, "internal_error")

    html = get(signed_in(env.teacher), path(env)).content.decode()

    assert "Проверено" in row_of(html, done) and "8,00" in row_of(html, done)
    assert "Сбой проверки" in row_of(html, failed) and "0,00" not in row_of(html, failed)
    assert "Не проверялась" in row_of(html, fresh)


def test_list_is_filtered_by_assignment():
    env = attempt_setup()
    second = new_assignment(env.author, env.course)
    publish(env.author, second, statement="# Второе задание")
    open_assignment(env.teacher, env.offering, second)
    first_sub = submission_of(env)
    second_sub = submission_of(SimpleNamespace(**vars(env) | {"assignment": second}))
    client = signed_in(env.teacher)

    html = get(client, path(env)).content.decode()
    assert str(first_sub.uuid) in html and str(second_sub.uuid) in html
    assert f'<option value="{second.uuid}">Второе задание</option>' in html

    html = get(client, f"{path(env)}?assignment={second.uuid}").content.decode()
    assert str(second_sub.uuid) in html and str(first_sub.uuid) not in html
    assert f'<option value="{second.uuid}" selected>' in html

    assert get(client, path(env) + "?assignment=x").status_code == 404


def test_pager_keeps_the_filter(monkeypatch):
    env = attempt_setup()
    submission_of(env)
    submission_of(env)
    monkeypatch.setattr(assignments, "REVIEW_PAGE", 1)

    html = get(signed_in(env.teacher), f"{path(env)}?assignment={env.assignment.uuid}").content.decode()

    assert f'href="?page=2&amp;assignment={env.assignment.uuid}"' in html


def test_summaries_and_filter_values_stay_inside_the_area():
    env = attempt_setup(count=2)
    sub = submission_of(env)
    other = make_teacher(env.offering, env.offering.group_uuids[1])

    assert grades.review_summaries(env.teacher, [sub.uuid])[sub.uuid].status is None
    assert grades.review_summaries(other, [sub.uuid, uuid4()]) == {}
    assert grades.review_summaries(env.student, [sub.uuid]) == {}
    assert assignments.review_assignments(env.teacher, env.offering.uuid) == (env.assignment.uuid,)
    assert assignments.review_assignments(other, env.offering.uuid) == ()
