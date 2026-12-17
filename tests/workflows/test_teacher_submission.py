"""Страница одной отправки у преподавателя."""

from decimal import Decimal
from uuid import uuid4

import pytest
from assessment_support import outcomes, published, service, submission_of
from assignment_support import attempt_setup
from course_support import ADMIN, make_invite, make_offering, make_teacher
from django.db.models import F
from django.utils import timezone
from people import actor, make_user
from web import get, post, signed_in

from modules.academic_structure import commands as groups
from modules.academic_structure import queries as academic
from modules.assessment import commands as assessment
from modules.assessment import queries as grades
from modules.assessment.models import GradeRevision
from modules.assignments.exceptions import NotFound
from modules.assignments.models import SubmissionArtifact
from modules.courses import commands as courses
from modules.courses.models import CourseTeacherAssignment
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


def graded_submission(env):
    published(env)
    sub = sent(env)
    return sub, checked(env, sub, total=False)


def form(score="8,5", reason="засчитано за подход", number="1"):
    return {"final_score": score, "reason": reason, "expected_number": number}


def current(env, sub):
    return grades.get_result(env.teacher, sub.uuid).grade


# AC-010-03
def test_teacher_changes_the_grade_and_the_previous_one_stays():
    env = attempt_setup()
    sub, _ = graded_submission(env)
    client = signed_in(env.teacher)
    assert f'action="{path(env, sub)}/grade"' in get(client, path(env, sub)).content.decode()

    response = post(client, path(env, sub) + "/grade", form())

    assert response.status_code == 302 and response["Location"] == path(env, sub)
    assert (current(env, sub).number, current(env, sub).final_score) == (2, Decimal("8.50"))
    assert [r.number for r in grades.grade_revisions(env.teacher, sub.uuid)] == [2, 1]
    html = get(client, path(env, sub)).content.decode()
    assert "8,50 из 10" in html and 'name="expected_number" value="2"' in html


# AC-010-07
@pytest.mark.parametrize(
    "data",
    [
        form(reason="  "),
        form(score="-1"),
        form(score="10,01"),
        form(score="7,123"),
        form(score="NaN"),
        form(score="abc"),
        form(score=""),
        form(number="x"),
    ],
)
def test_bad_input_creates_no_revision_and_keeps_the_form(data):
    env = attempt_setup()
    sub, _ = graded_submission(env)

    response = post(signed_in(env.teacher), path(env, sub) + "/grade", data)

    assert response.status_code == 422 and 'role="alert"' in response.content.decode()
    assert f'value="{data["reason"]}"' in response.content.decode()
    assert current(env, sub).number == 1


# AC-010-14
def test_second_of_two_edits_gets_a_conflict_with_the_fresh_grade():
    env = attempt_setup()
    sub, grade = graded_submission(env)
    assessment.revise_grade(env.teacher, grade.uuid, Decimal("9"), "первое исправление", 1)

    response = post(signed_in(env.teacher), path(env, sub) + "/grade", form(score="2", reason="моё"))
    html = response.content.decode()

    assert response.status_code == 409 and "Оценку уже изменили" in html
    assert "9,00 из 10" in html and 'value="моё"' in html and 'name="expected_number" value="2"' in html
    assert current(env, sub).final_score == Decimal("9.00")


# AC-010-06, 08
def test_outsiders_cannot_change_the_grade():
    env = attempt_setup(count=2)
    sub, _ = graded_submission(env)
    url = path(env, sub) + "/grade"
    other_group = make_teacher(env.offering, env.offering.group_uuids[1])

    assert post(signed_in(), url, form()).status_code == 302
    assert post(signed_in(env.student), url, form()).status_code == 403
    assert post(signed_in(env.teacher, mfa=False), url, form()).status_code == 403
    assert post(signed_in(other_group), url, form()).status_code == 404
    assert post(signed_in(make_teacher(make_offering())), url, form()).status_code == 404
    assert post(signed_in(env.teacher, enforce_csrf_checks=True), url, form()).status_code == 403
    assert get(signed_in(env.teacher), url).status_code == 405
    assert current(env, sub).number == 1


def test_there_is_nothing_to_correct_without_a_grade():
    env = attempt_setup()
    sub = sent(env)
    client = signed_in(env.teacher)

    assert "Изменить оценку" not in get(client, path(env, sub)).content.decode()
    assert post(client, path(env, sub) + "/grade", form()).status_code == 404


# AC-010-14
def test_input_error_does_not_let_the_next_save_overwrite_a_newer_grade():
    env = attempt_setup()
    sub, grade = graded_submission(env)
    client = signed_in(env.teacher)
    assessment.revise_grade(env.teacher, grade.uuid, Decimal("9"), "первое исправление", 1)

    refused = post(client, path(env, sub) + "/grade", form(score="11"))

    assert refused.status_code == 422 and 'name="expected_number" value="1"' in refused.content.decode()
    assert post(client, path(env, sub) + "/grade", form(score="2")).status_code == 409
    assert current(env, sub).final_score == Decimal("9.00")


def test_reason_pasted_with_non_breaking_spaces_and_tabs_is_accepted():
    env = attempt_setup()
    sub, _ = graded_submission(env)
    data = form(reason="засчитано за\tподход")

    assert post(signed_in(env.teacher), path(env, sub) + "/grade", data).status_code == 302
    assert grades.grade_revisions(env.teacher, sub.uuid)[0].reason == "засчитано за подход"


def test_ended_teacher_assignment_closes_the_pages():
    env = attempt_setup()
    sub, _ = graded_submission(env)
    client = signed_in(env.teacher)
    CourseTeacherAssignment.objects.filter(user_id=env.teacher.user_uuid).update(ended_at=timezone.now())

    assert get(client, path(env, sub)).status_code == 404
    assert post(client, path(env, sub) + "/grade", form()).status_code == 404
    assert GradeRevision.objects.count() == 1


def test_transferred_student_moves_to_the_new_group_teacher():
    env = attempt_setup(count=2)
    sub, _ = graded_submission(env)
    first, second = (make_teacher(env.offering, g) for g in env.offering.group_uuids)
    admin = actor("admin", user=make_user().uuid)
    version = academic.current_membership(admin, env.student.user_uuid).version
    groups.transfer(admin, env.student.user_uuid, env.offering.group_uuids[1], "перевод", version)

    assert get(signed_in(first), path(env, sub)).status_code == 404
    assert post(signed_in(first), path(env, sub) + "/grade", form()).status_code == 404
    assert get(signed_in(second), path(env, sub)).status_code == 200


def test_submission_of_one_offering_is_not_reachable_through_another():
    env = attempt_setup()
    sub, _ = graded_submission(env)
    other = make_offering(group_ids=env.offering.group_uuids, course=env.course)
    courses.assign_teacher(ADMIN, other.uuid, env.teacher.user_uuid, None)
    invite = make_invite(other, env.teacher)
    request = courses.request_join(env.student, invite.code)
    courses.approve_join(env.teacher, [request.uuid])
    client = signed_in(env.teacher)

    assert str(sub.uuid) not in get(client, f"/teaching/{other.uuid}/submissions").content.decode()
    foreign = f"/teaching/{other.uuid}/submissions/{sub.uuid}"
    assert get(client, foreign).status_code == 404
    assert post(client, foreign + "/grade", form()).status_code == 404


def test_expired_session_is_sent_to_login():
    env = attempt_setup()
    sub, _ = graded_submission(env)
    client = signed_in(env.teacher)
    User.objects.filter(uuid=env.teacher.user_uuid).update(session_epoch=F("session_epoch") + 1)

    assert get(client, path(env, sub)).status_code == 302
    assert post(client, path(env, sub) + "/grade", form()).status_code == 302
    assert current(env, sub).number == 1


def test_long_solution_line_scrolls_inside_its_block():
    env = attempt_setup()
    sub = sent(env)

    assert '<pre class="review-code">' in page(env, sub)


def first(score="9", reason="проверено вручную"):
    return form(score, reason, number="0")


def failed(env, sub):
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "internal_error")


def test_teacher_gives_the_first_grade_after_a_technical_failure():
    env = attempt_setup()
    published(env)
    sub = sent(env)
    failed(env, sub)
    client = signed_in(env.teacher)
    html = get(client, path(env, sub)).content.decode()
    assert f'action="{path(env, sub)}/grade"' in html and 'name="expected_number" value="0"' in html

    response = post(client, path(env, sub) + "/grade", first())

    assert response.status_code == 302
    html = get(client, path(env, sub)).content.decode()
    assert "9,00 из 10" in html and "проверено вручную" in html and "Технический сбой проверки" in html
    assert 'name="expected_number" value="1"' in html


def test_grade_without_any_check_is_shown_on_the_page_and_in_the_list():
    env = attempt_setup()
    sub = sent(env)
    client = signed_in(env.teacher)

    post(client, path(env, sub) + "/grade", first())

    html = get(client, path(env, sub)).content.decode()
    assert "Проверка не запускалась" in html and "Проверка завершена" not in html
    assert "9,00 из 10" in html
    assert "9,00" in get(client, f"/teaching/{env.offering.uuid}/submissions").content.decode()


def test_no_first_grade_form_while_a_check_is_waiting():
    env = attempt_setup()
    published(env)
    sub = sent(env)
    assessment.start_run(service(), sub.uuid)
    client = signed_in(env.teacher)

    assert "/grade" not in get(client, path(env, sub)).content.decode()
    response = post(client, path(env, sub) + "/grade", first())

    assert response.status_code == 422 and 'role="alert"' in response.content.decode()
    assert grades.get_result(env.teacher, sub.uuid).grade is None


def test_bad_first_grade_keeps_the_form():
    env = attempt_setup()
    sub = sent(env)

    response = post(signed_in(env.teacher), path(env, sub) + "/grade", first(score="11", reason="моё"))
    html = response.content.decode()

    assert response.status_code == 422 and 'role="alert"' in html
    assert 'value="моё"' in html and 'value="11"' in html and 'name="expected_number" value="0"' in html


# AC-010-14
def test_late_first_grade_gets_a_conflict_and_does_not_prefill_the_total():
    env = attempt_setup()
    sub = sent(env)
    client = signed_in(env.teacher)
    post(client, path(env, sub) + "/grade", first(score="6"))

    response = post(client, path(env, sub) + "/grade", first(score="3", reason="моё"))
    html = response.content.decode()

    # балл за решение нельзя подставить в поле итога, штраф потерялся бы
    assert response.status_code == 409 and "6,00 из 10" in html
    assert 'value="3"' not in html and 'value="моё"' in html and 'name="expected_number" value="1"' in html


def test_outsiders_cannot_give_the_first_grade():
    env = attempt_setup(count=2)
    sub = sent(env)
    url = path(env, sub) + "/grade"
    other_group = make_teacher(env.offering, env.offering.group_uuids[1])

    assert post(signed_in(env.student), url, first()).status_code == 403
    assert post(signed_in(env.teacher, mfa=False), url, first()).status_code == 403
    assert post(signed_in(other_group), url, first()).status_code == 404
    assert grades.get_result(env.teacher, sub.uuid) is None


def test_a_version_mismatch_is_explained_to_the_teacher_without_the_internal_kind():
    env = attempt_setup()
    published(env)
    sub = sent(env)
    run = assessment.start_run(service(), sub.uuid)
    assessment.record_failure(service(), run.uuid, "engine_version_mismatch")

    html = page(env, sub)

    assert "Технический сбой проверки" in html and "версия СУБД" in html
    assert "engine_version_mismatch" not in html and "Оценки пока нет" in html
