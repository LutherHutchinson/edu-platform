"""Список отправок на странице преподавателя."""

from types import SimpleNamespace

import pytest
from assessment_support import submission_of
from assignment_support import attempt_setup, open_assignment
from course_support import enroll, make_offering, make_teacher
from web import get, signed_in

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
    assert "с опозданием" in html and "UTC" in html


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
