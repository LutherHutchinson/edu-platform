from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from assessment_support import submission_of
from assignment_support import attempt_setup, open_assignment
from course_support import enroll, make_offering, make_student, make_teacher
from django.utils import timezone
from people import actor, guest

from modules.assignments import queries
from modules.assignments.exceptions import Forbidden, NotFound, ValidationError
from modules.courses import queries as courses
from modules.courses.models import Enrollment

pytestmark = pytest.mark.django_db


def two_groups():
    env = attempt_setup(count=2)
    open_assignment(env.teacher, env.offering, env.assignment, group=1)
    other = SimpleNamespace(**vars(env) | {"student": enroll(env.offering, env.teacher, group=1)})
    return env, other


def ids(page):
    return [item.submission for item in page.items]


# AC-009-12, AC-010-06
def test_teacher_of_a_group_sees_only_their_students():
    env, other = two_groups()
    mine = submission_of(env, accepted_at=timezone.now() - timedelta(minutes=5))
    theirs = submission_of(other)
    first = make_teacher(env.offering, env.offering.group_uuids[0])

    assert ids(queries.review_queue(first, env.offering.uuid)) == [mine.uuid]
    assert ids(queries.review_queue(env.teacher, env.offering.uuid)) == [theirs.uuid, mine.uuid]


def test_item_carries_student_assignment_and_lateness():
    env = attempt_setup()
    sub = submission_of(env, late=True)

    (item,) = queries.review_queue(env.teacher, env.offering.uuid).items

    assert (item.submission, item.student, item.assignment, item.is_late) == (
        sub.uuid,
        env.student.user_uuid,
        env.assignment.uuid,
        True,
    )
    assert item.accepted_at == sub.accepted_at


def test_list_follows_the_same_area_rule_as_can_review():
    env, other = two_groups()
    subs = [submission_of(env), submission_of(other)]
    teachers = [env.teacher, *(make_teacher(env.offering, g) for g in env.offering.group_uuids)]

    for teacher in teachers:
        listed = set(ids(queries.review_queue(teacher, env.offering.uuid)))
        assert listed == {s.uuid for s in subs if queries.can_review(teacher, s.uuid)}


def test_withdrawn_student_is_not_listed():
    env = attempt_setup()
    submission_of(env)
    Enrollment.objects.filter(user_id=env.student.user_uuid).update(status="withdrawn")

    assert ids(queries.review_queue(env.teacher, env.offering.uuid)) == []


def test_filter_by_assignment_and_pages(monkeypatch):
    env = attempt_setup()
    now = timezone.now()
    subs = [submission_of(env, accepted_at=now - timedelta(minutes=10 - n)) for n in range(3)]
    monkeypatch.setattr(queries, "REVIEW_PAGE", 2)

    first = queries.review_queue(env.teacher, env.offering.uuid)
    second = queries.review_queue(env.teacher, env.offering.uuid, page=2)

    assert (ids(first), first.has_next) == ([subs[2].uuid, subs[1].uuid], True)
    assert (ids(second), second.has_next) == ([subs[0].uuid], False)
    assert ids(queries.review_queue(env.teacher, env.offering.uuid, env.assignment.uuid)) == ids(first)
    assert ids(queries.review_queue(env.teacher, env.offering.uuid, uuid4())) == []


@pytest.mark.parametrize("page", [0, -1, "1", True, 10**9])
def test_bad_page_is_refused(page):
    env = attempt_setup()

    with pytest.raises(ValidationError):
        queries.review_queue(env.teacher, env.offering.uuid, page=page)


# AC-010-06, 08
def test_outsiders_get_no_list():
    env = attempt_setup()
    submission_of(env)
    stranger = make_teacher(make_offering())

    with pytest.raises(NotFound):
        queries.review_queue(stranger, env.offering.uuid)
    with pytest.raises(NotFound):
        queries.review_queue(env.teacher, uuid4())
    no_mfa = actor("teacher", user=env.teacher.user_uuid, mfa=False)
    for who in (env.student, make_student(), no_mfa, actor("admin"), guest()):
        with pytest.raises(Forbidden):
            queries.review_queue(who, env.offering.uuid)


def test_reviewed_students_are_the_active_students_of_the_area():
    env, other = two_groups()
    second = make_teacher(env.offering, env.offering.group_uuids[1])

    assert set(courses.reviewed_students(env.teacher, env.offering.uuid)) == {
        env.student.user_uuid,
        other.student.user_uuid,
    }
    assert set(courses.reviewed_students(second, env.offering.uuid)) == {other.student.user_uuid}
