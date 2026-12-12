"""Страница одной отправки у преподавателя."""

from decimal import Decimal
from uuid import uuid4

import pytest
from assessment_support import outcomes, published, service, submission_of
from assignment_support import attempt_setup
from course_support import make_offering, make_teacher
from web import get, signed_in

from modules.assessment import commands as assessment
from modules.assessment import queries as grades
from modules.assignments.exceptions import NotFound
from modules.assignments.models import SubmissionArtifact
from modules.identity.models import User

pytestmark = pytest.mark.django_db

SQL = "SELECT name FROM field WHERE id < 5 -- <script>alert(1)</script>"


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


def path(env, sub):
    return f"/teaching/{env.offering.uuid}/submissions/{sub.uuid}"


def sent(env, sql=SQL, **kwargs):
    sub = submission_of(env, **kwargs)
    SubmissionArtifact.objects.create(submission=sub, kind="code", manifest_entry={"slots": {"sql": sql}})
    return sub


def checked(env, sub, **results):
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_result(service(), run.uuid, outcomes(**results))
    return grades.get_result(env.teacher, sub.uuid).grade


def page(env, sub):
    return get(signed_in(env.teacher), path(env, sub)).content.decode()


def test_teacher_reads_solution_result_and_grade_history():
    env = attempt_setup()
    published(env)
    sub = sent(env, late=True)
    grade = checked(env, sub, total=False)
    assessment.revise_grade(env.teacher, grade.uuid, Decimal("8"), "засчитано за подход", 1)
    name = User.objects.get(uuid=env.student.user_uuid).full_name
    teacher = User.objects.get(uuid=env.teacher.user_uuid).full_name

    html = page(env, sub)

    assert name in html and "с опозданием" in html
    assert '<span class="k">SELECT</span>' in html
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert "Проверка завершена" in html and "Критерий count: выполнен" in html and "Критерий sum: не выполнен" in html
    assert "8,00 из 10" in html
    assert "засчитано за подход" in html and teacher in html and "Автопроверка" in html
    assert "SELECT 1 AS count" not in html


def test_unchecked_submission_has_no_grade():
    env = attempt_setup()
    sub = sent(env)

    html = page(env, sub)

    assert "Проверка не запускалась" in html
    assert "Оценки пока нет" in html and " из 10" not in html


def test_technical_failure_is_not_a_zero():
    env = attempt_setup()
    published(env)
    sub = sent(env)
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "internal_error")

    html = page(env, sub)

    assert "Технический сбой проверки" in html and "Оценки пока нет" in html
    assert "internal_error" not in html


# AC-009-04, AC-010-06
def test_refusals_do_not_reveal_the_submission():
    env = attempt_setup(count=2)
    sub = sent(env)
    url = path(env, sub)
    other = make_offering()
    other_group = make_teacher(env.offering, env.offering.group_uuids[1])

    assert get(signed_in(), url).status_code == 302
    assert get(signed_in(env.student), url).status_code == 403
    assert get(signed_in(env.teacher, mfa=False), url).status_code == 403
    assert get(signed_in(other_group), url).status_code == 404
    assert get(signed_in(make_teacher(other)), url).status_code == 404
    assert get(signed_in(make_teacher(other)), f"/teaching/{other.uuid}/submissions/{sub.uuid}").status_code == 404
    assert get(signed_in(env.teacher), f"/teaching/{env.offering.uuid}/submissions/{uuid4()}").status_code == 404


def test_history_is_only_for_the_area_teacher():
    env = attempt_setup(count=2)
    sub = sent(env)

    assert grades.grade_revisions(env.teacher, sub.uuid) == ()
    for who in (env.student, make_teacher(env.offering, env.offering.group_uuids[1])):
        with pytest.raises(NotFound):
            grades.grade_revisions(who, sub.uuid)


def test_list_opens_the_submission():
    env = attempt_setup()
    sub = sent(env)

    html = get(signed_in(env.teacher), f"/teaching/{env.offering.uuid}/submissions").content.decode()

    assert f'class="quiet" href="{path(env, sub)}"' in html
