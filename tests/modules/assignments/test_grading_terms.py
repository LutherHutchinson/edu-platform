from decimal import Decimal
from uuid import uuid4

import pytest
from assessment_support import submission_of
from assignment_support import attempt_setup
from course_support import make_offering, make_teacher
from django.utils import timezone
from people import actor, guest

from modules.assignments import commands, queries
from modules.assignments.exceptions import NotFound
from modules.assignments.models import LatePolicyVersion
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def test_terms_hold_the_maximum_the_acceptance_time_the_due_time_and_the_pinned_policy():
    env = attempt_setup()
    sub = submission_of(env)

    got = queries.get_grading_terms(service(), sub.uuid)

    assert (got.submission, got.assignment) == (sub.uuid, env.assignment.uuid)
    assert (got.max_score, got.accepted_at, got.due_at, got.late_policy) == (Decimal("10"), sub.accepted_at, None, None)
    assert got.assignment_version == sub.attempt.assignment_version.uuid


def test_the_policy_pinned_to_the_submission_is_returned_not_the_latest_one():
    env = attempt_setup()
    ref = commands.set_late_policy(
        env.teacher, env.offering.uuid, env.assignment.uuid, "cap", {"cap_percent": 70}, None
    )
    sub = submission_of(env, policy=LatePolicyVersion.objects.get(uuid=ref.uuid), due_at=timezone.now())
    commands.set_late_policy(env.teacher, env.offering.uuid, env.assignment.uuid, "manual", {}, 1)

    got = queries.get_grading_terms(env.teacher, sub.uuid)

    assert got.late_policy is not None and got.late_policy.uuid == ref.uuid
    assert got.due_at is not None


@pytest.mark.parametrize("who", ["owner", "teacher", "service"])
def test_the_owner_the_teacher_of_the_area_and_the_service_read_the_terms(who):
    env = attempt_setup()
    sub = submission_of(env)
    people = {"owner": env.student, "teacher": env.teacher, "service": service()}

    assert queries.get_grading_terms(people[who], sub.uuid).submission == sub.uuid


@pytest.mark.parametrize("who", ["guest", "other_student", "other_teacher", "admin"])
def test_others_get_the_same_refusal_as_for_an_unknown_submission(who):
    env = attempt_setup()
    sub = submission_of(env)
    people = {
        "guest": guest(),
        "other_student": actor(user=uuid4()),
        "other_teacher": make_teacher(make_offering()),
        "admin": actor("admin"),
    }

    with pytest.raises(NotFound):
        queries.get_grading_terms(people[who], sub.uuid)
    with pytest.raises(NotFound):
        queries.get_grading_terms(env.student, uuid4())


def test_a_version_of_the_task_is_read_by_the_content_role_and_the_service_only():
    from assignment_support import content, publish

    env = attempt_setup()
    ref = publish(env.author, env.assignment)

    assert queries.get_version(env.author, ref.uuid).uuid == ref.uuid
    assert queries.get_version(service(), ref.uuid).max_score == ref.max_score
    for who in (env.student, env.teacher, guest(), content(mfa=False)):
        with pytest.raises(Exception) as err:
            queries.get_version(who, ref.uuid)
        assert type(err.value).__name__ == "Forbidden"
    with pytest.raises(NotFound):
        queries.get_version(env.author, uuid4())


def test_terms_hold_the_owner_and_the_snapshot_of_the_submission():
    env = attempt_setup()
    snapshot = uuid4()
    sub = submission_of(env, snapshot=snapshot)

    got = queries.get_grading_terms(service(), sub.uuid)

    assert (got.user, got.snapshot) == (env.student.user_uuid, snapshot)


def test_terms_have_no_snapshot_when_the_submission_holds_none():
    env = attempt_setup()
    sub = submission_of(env)

    assert queries.get_grading_terms(service(), sub.uuid).snapshot is None


def test_terms_hold_the_engine_and_version_pinned_to_the_submission():
    env = attempt_setup()
    sub = submission_of(env)

    got = queries.get_grading_terms(service(), sub.uuid)

    assert (got.engine, got.engine_version) == (sub.engine, sub.engine_version)
    assert (got.engine, got.engine_version) == (
        sub.attempt.assignment_version.engine,
        sub.attempt.assignment_version.engine_version,
    )
