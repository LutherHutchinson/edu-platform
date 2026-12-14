"""Страница «Доступ и сроки» (WORK-M1A-027, срез 2)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from assignment_support import content, make_course, new_assignment, publish
from course_support import enroll, make_offering, make_student, make_teacher
from django.utils import timezone
from knowledge_support import new_lecture
from people import actor, make_user
from web import get, post, signed_in

from modules.assignments.models import LatePolicyVersion
from modules.courses import queries as courses
from modules.courses.models import AvailabilityRule, Deadline

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    course = make_course()
    offering = make_offering(2, course=course)
    teacher = make_teacher(offering)
    lecture = new_lecture(course=course.uuid, markdown="# Выборка")
    author = content()
    assignment = new_assignment(author, course)
    publish(author, assignment, statement="# Первый запрос\n\nУсловие")
    return SimpleNamespace(
        course=course,
        offering=offering,
        group=offering.group_uuids[0],
        other=offering.group_uuids[1],
        teacher=teacher,
        lecture=lecture,
        assignment=assignment,
        student=enroll(offering, teacher),
        base=f"/teaching/{offering.uuid}/schedule",
    )


def stamp(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


def moment(days):
    return (datetime.now(UTC) + timedelta(days=days)).replace(second=0, microsecond=0)


def access(stage, **kw):
    return {
        "group": str(stage.group),
        "kind": "lecture",
        "target": str(stage.lecture.uuid),
        "opens_at": stamp(moment(-1)),
        "closes_at": stamp(moment(30)),
        "expected_version": "",
    } | kw


def deadline(stage, **kw):
    return {
        "group": str(stage.group),
        "target": str(stage.assignment.uuid),
        "due_at": stamp(moment(7)),
        "cutoff_at": stamp(moment(14)),
        "reason": "по графику",
        "expected_number": "",
    } | kw


def policy(stage, **kw):
    return {
        "group": str(stage.group),
        "target": str(stage.assignment.uuid),
        "mode": "deduction",
        "percent_per_day": "10",
        "max_penalty": "50,5",
        "cap_percent": "",
        "expected_number": "",
    } | kw


def web(stage):
    return signed_in(stage.teacher)


def test_an_opened_lecture_reaches_the_student(stage):
    done = post(web(stage), f"{stage.base}/availability", access(stage))
    lecture = f"/my/courses/{stage.offering.uuid}/lectures/{stage.lecture.uuid}"

    assert done.status_code == 302 and done["Location"] == f"{stage.base}?group={stage.group}&saved=1"
    assert get(signed_in(stage.student), lecture).status_code == 200


def test_the_page_lists_what_the_course_has_with_current_values(stage):
    client, opens, due = web(stage), moment(-2), moment(5)
    post(client, f"{stage.base}/availability", access(stage, opens_at=stamp(opens)))
    post(client, f"{stage.base}/deadline", deadline(stage, due_at=stamp(due)))
    post(client, f"{stage.base}/late-policy", policy(stage))

    html = get(client, f"{stage.base}?group={stage.group}").content.decode()

    assert "Выборка" in html and "Первый запрос" in html
    assert f'value="{stamp(opens)}"' in html and f'value="{stamp(due)}"' in html
    assert 'name="expected_version" value="1"' in html
    assert html.count('name="expected_number" value="1"') == 2
    assert 'value="10.00"' in html and 'value="50.50"' in html
    assert "Europe/Moscow" in html and "UTC" not in html


def test_the_entered_deadline_is_university_time(stage):
    day = moment(7).date()

    post(web(stage), f"{stage.base}/deadline", deadline(stage, due_at=f"{day}T15:00", cutoff_at=""))

    found = courses.effective_deadline(
        stage.student, stage.student.user_uuid, stage.offering.uuid, stage.assignment.uuid
    )
    assert (found.due_at, found.cutoff_at) == (datetime(day.year, day.month, day.day, 12, tzinfo=UTC), None)


@pytest.mark.parametrize(
    "mode,fields,saved",
    [
        ("deduction", {"percent_per_day": "10", "max_penalty": "50,5"}, (Decimal("10"), Decimal("50.5"), None)),
        ("cap", {"cap_percent": "70"}, (None, None, Decimal("70"))),
        ("manual", {"percent_per_day": "10"}, (None, None, None)),
    ],
)
def test_the_late_policy_takes_the_fields_of_its_mode(stage, mode, fields, saved):
    done = post(web(stage), f"{stage.base}/late-policy", policy(stage, mode=mode, **fields))

    row = LatePolicyVersion.objects.get()
    assert done.status_code == 302
    assert (row.mode, row.percent_per_day, row.max_penalty, row.cap_percent) == (mode, *saved)


@pytest.mark.parametrize("path,data,model", [
    ("availability", access, AvailabilityRule),
    ("deadline", deadline, Deadline),
    ("late-policy", policy, LatePolicyVersion),
])  # fmt: skip
def test_the_same_form_twice_is_one_change(stage, path, data, model):
    client, sent = web(stage), data(stage)

    first = post(client, f"{stage.base}/{path}", sent)
    again = post(client, f"{stage.base}/{path}", sent)

    assert first.status_code == again.status_code == 302
    assert model.objects.count() == 1


@pytest.mark.parametrize("path,data,change", [
    ("availability", access, {"closes_at": "2030-01-01T00:00"}),
    ("deadline", deadline, {"due_at": "2030-01-01T00:00", "cutoff_at": ""}),
    ("late-policy", policy, {"mode": "manual"}),
])  # fmt: skip
def test_a_value_changed_elsewhere_is_not_overwritten(stage, path, data, change):
    client = web(stage)
    post(client, f"{stage.base}/{path}", data(stage))
    before = get(client, f"{stage.base}?group={stage.group}").content.decode()

    res = post(client, f"{stage.base}/{path}", data(stage, **change))

    assert res.status_code == 409 and 'role="alert"' in res.content.decode()
    after = get(client, f"{stage.base}?group={stage.group}").content.decode()
    assert after.count('value="2030-01-01T00:00"') == before.count('value="2030-01-01T00:00"') == 0


@pytest.mark.parametrize("path,data,change", [
    ("availability", access, {"opens_at": "2030-01-02T00:00", "closes_at": "2030-01-01T00:00"}),
    ("availability", access, {"opens_at": "завтра"}),
    ("availability", access, {"closes_at": ""}),
    ("availability", access, {"opens_at": "2030-01-01T00:00+03:00"}),
    ("availability", access, {"expected_version": "x"}),
    ("deadline", deadline, {"reason": " "}),
    ("deadline", deadline, {"due_at": "2030-01-02T00:00", "cutoff_at": "2030-01-01T00:00"}),
    ("late-policy", policy, {"percent_per_day": "101"}),
    ("late-policy", policy, {"percent_per_day": "много"}),
    ("late-policy", policy, {"mode": "unknown"}),
])  # fmt: skip
def test_bad_input_is_explained_and_nothing_changes(stage, path, data, change):
    res = post(web(stage), f"{stage.base}/{path}", data(stage, **change))

    assert res.status_code == 422 and 'role="alert"' in res.content.decode()
    assert not AvailabilityRule.objects.exists() and not Deadline.objects.exists()
    assert not LatePolicyVersion.objects.exists()


@pytest.mark.parametrize("path,data", [("availability", access), ("deadline", deadline), ("late-policy", policy)])
def test_a_target_outside_the_course_is_not_found(stage, path, data):
    foreign = new_lecture(course=make_course().uuid)

    for target in (foreign.uuid, uuid4()):
        assert post(web(stage), f"{stage.base}/{path}", data(stage, target=str(target))).status_code == 404
    assert not AvailabilityRule.objects.exists() and not Deadline.objects.exists()


def test_a_group_teacher_works_with_the_own_group_only(stage):
    teacher = make_teacher(stage.offering, stage.group)
    client = signed_in(teacher)

    html = get(client, stage.base).content.decode()
    refused = post(client, f"{stage.base}/availability", access(stage, group=str(stage.other)))
    late = post(client, f"{stage.base}/late-policy", policy(stage))

    assert f"group={stage.other}" not in html
    # политика опоздания общая для потока, её задаёт преподаватель всего потока
    assert "late-policy" not in html
    assert refused.status_code == late.status_code == 403
    assert not AvailabilityRule.objects.exists() and not LatePolicyVersion.objects.exists()


@pytest.mark.parametrize("who,status", [
    (make_student, 403),
    (lambda: actor("content", user=make_user().uuid), 403),
    (lambda: actor("teacher", mfa=False, user=make_user().uuid), 403),
    (lambda: make_teacher(make_offering()), 404),
    (None, 302),
])  # fmt: skip
def test_only_the_teacher_of_the_offering_opens_and_changes(stage, who, status):
    client = signed_in(who()) if who else signed_in()

    assert get(client, stage.base).status_code == status
    for path, data in (("availability", access), ("deadline", deadline), ("late-policy", policy)):
        assert post(client, f"{stage.base}/{path}", data(stage)).status_code == status, path
    assert not AvailabilityRule.objects.exists() and not Deadline.objects.exists()
    assert not LatePolicyVersion.objects.exists()


def test_the_offering_page_leads_here(stage):
    html = get(web(stage), f"/teaching/{stage.offering.uuid}").content.decode()

    assert f'href="{stage.base}"' in html
