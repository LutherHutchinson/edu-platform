from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from course_support import ADMIN, enroll, make_invite, make_offering, make_teacher
from django.utils import timezone
from people import guest
from submit_support import hours, set_due

from modules.assignments import commands, queries
from modules.assignments.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.assignments.models import Attempt, Submission, SubmissionArtifact
from modules.audit import queries as audit
from modules.audit.contracts import ObjectRef
from modules.courses import commands as course_commands
from modules.environments.models import Environment, Snapshot, Workspace
from modules.operations.models import Operation
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def submitting(env=None):
    env = env or attempt_setup()
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 1", None)
    op = commands.accept_submit(env.student, ref.uuid, 1, "key-1")
    return env, ref, op


def make_submission(ref, late=False):
    attempt = Attempt.objects.get(uuid=ref.uuid)
    sub = Submission.objects.create(
        attempt=attempt,
        idempotency_key="key-1",
        payload_hash="a" * 64,
        accepted_at=timezone.now(),
        engine="postgresql",
        engine_version="18",
        manifest={},
        is_late=late,
    )
    SubmissionArtifact.objects.create(submission=sub, kind="code", manifest_entry={"slots": {"main": "SELECT 1"}})
    return sub


# F-SUB-01: команды только для сервисной роли
@pytest.mark.parametrize("who", ["student", "guest", "teacher"])
def test_service_commands_refuse_everyone_but_the_service_role(who):
    env, _, op = submitting()
    actor = {"student": env.student, "guest": guest(), "teacher": env.teacher}[who]

    with pytest.raises(Forbidden):
        commands.complete_submit(actor, op.uuid, {"snapshot": str(uuid4())})
    with pytest.raises(Forbidden):
        commands.fail_submit(actor, op.uuid, "submit_failed")

    assert Attempt.objects.get(submit_operation=op.uuid).status == "submitting"


def test_complete_submit_checks_the_operation_the_state_and_the_manifest():
    _, ref, op = submitting()

    with pytest.raises(NotFound):
        commands.complete_submit(service(), uuid4(), {"snapshot": str(uuid4())})
    for bad in ({}, {"snapshot": "x"}, {"snapshot": 5}, {"snapshot": str(uuid4()), "extra": 1}, "x", None):
        with pytest.raises(ValidationError):
            commands.complete_submit(service(), op.uuid, bad)
    with pytest.raises(NotFound):
        commands.complete_submit(service(), op.uuid, {"snapshot": str(uuid4())})

    assert Submission.objects.count() == 0
    Attempt.objects.filter(uuid=ref.uuid).update(status="in_progress")
    with pytest.raises(Conflict):
        commands.complete_submit(service(), op.uuid, {"snapshot": str(uuid4())})


# F-SUB-07, AC-009-09
def test_fail_submit_reopens_the_attempt_and_keeps_the_request_time_and_the_draft_hash():
    _, ref, op = submitting()
    before = Attempt.objects.get(uuid=ref.uuid)

    commands.fail_submit(service(), op.uuid, "snapshot_failed")

    row = Attempt.objects.get(uuid=ref.uuid)
    # операция остаётся в попытке: по ней повторный fail_submit находит её и ничего не меняет
    assert (row.status, row.submit_key, row.submit_operation) == ("in_progress", "", op.uuid)
    assert (row.submit_accepted_at, row.submit_content_hash) == (before.submit_accepted_at, before.submit_content_hash)
    assert Submission.objects.count() == 0
    events = audit.events_for(ADMIN, ObjectRef("attempt", ref.uuid))
    assert [e.action for e in events][-1] == "submission.failed"
    assert "SELECT 1" not in repr(events)


def test_fail_submit_is_repeatable_and_validates_the_reason():
    _, ref, op = submitting()
    commands.fail_submit(service(), op.uuid, "snapshot_failed")

    commands.fail_submit(service(), op.uuid, "snapshot_failed")

    assert Attempt.objects.get(uuid=ref.uuid).status == "in_progress"
    for bad in ("", "x" * 51, None, 5, "bad reason"):
        with pytest.raises(ValidationError):
            commands.fail_submit(service(), op.uuid, bad)
    with pytest.raises(NotFound):
        commands.fail_submit(service(), uuid4(), "snapshot_failed")


def test_fail_submit_does_not_touch_a_submitted_attempt():
    _, ref, op = submitting()
    make_submission(ref)
    Attempt.objects.filter(uuid=ref.uuid).update(status="submitted")

    with pytest.raises(Conflict):
        commands.fail_submit(service(), op.uuid, "snapshot_failed")

    assert Attempt.objects.get(uuid=ref.uuid).status == "submitted"


def test_operation_row_is_untouched_by_fail_submit():
    _, _, op = submitting()

    commands.fail_submit(service(), op.uuid, "snapshot_failed")

    assert Operation.objects.get(uuid=op.uuid).status == "queued"


# F-SUB-02, AC-009-04, 08, 12
def test_owner_reads_the_submission_without_hidden_data():
    env, ref, _ = submitting()
    sub = make_submission(ref, late=True)

    got = queries.get_submission(env.student, sub.uuid)

    assert (got.uuid, got.attempt_uuid, got.is_late) == (sub.uuid, ref.uuid, True)
    assert (got.engine, got.engine_version) == ("postgresql", "18")
    assert [(a.kind, a.entry) for a in got.artifacts] == [("code", {"slots": {"main": "SELECT 1"}})]


def test_other_student_and_guest_do_not_see_the_submission():
    env, ref, _ = submitting()
    sub = make_submission(ref)
    other = enroll(env.offering, env.teacher)

    for who in (other, guest()):
        with pytest.raises(NotFound):
            queries.get_submission(who, sub.uuid)
    with pytest.raises(NotFound):
        queries.get_submission(env.student, uuid4())


def test_teacher_of_the_area_reviews_and_a_teacher_of_another_offering_does_not():
    env, ref, _ = submitting()
    sub = make_submission(ref)
    stranger = make_teacher(make_offering())

    assert queries.can_review(env.teacher, sub.uuid) is True
    assert queries.get_submission(env.teacher, sub.uuid).uuid == sub.uuid
    assert queries.can_review(stranger, sub.uuid) is False
    assert queries.can_review(env.student, sub.uuid) is False
    assert queries.can_review(guest(), sub.uuid) is False
    with pytest.raises(NotFound):
        queries.get_submission(stranger, sub.uuid)
    with pytest.raises(NotFound):
        queries.can_review(env.teacher, uuid4())


def ready_snapshot(environment):
    return Snapshot.objects.create(
        environment=environment, generation=1, db_name=f"snap_{uuid4().hex[:12]}", status="ready", size=1, token=uuid4()
    )


def attempt_environment(ref):
    return Environment.objects.get(uuid=Attempt.objects.get(uuid=ref.uuid).environment_id)


# F-SUB-01: снимок должен быть снят в среде этой попытки
def test_complete_submit_refuses_a_ready_snapshot_of_another_environment_of_the_same_student():
    env, ref, op = submitting()
    mine = attempt_environment(ref)
    other_ws = Workspace.objects.create(
        owner_id=env.student.user_uuid, offering_uuid=env.offering.uuid, kind="sandbox", engine=mine.engine
    )
    other = Environment.objects.create(
        workspace=other_ws, template=mine.template, engine=mine.engine, engine_version=mine.engine_version
    )

    with pytest.raises(NotFound):
        commands.complete_submit(service(), op.uuid, {"snapshot": str(ready_snapshot(other).uuid)})

    assert Submission.objects.count() == 0
    done = commands.complete_submit(service(), op.uuid, {"snapshot": str(ready_snapshot(mine).uuid)})
    assert Submission.objects.get().uuid == done.uuid


# F-SUB-03, AC-009-10: срок и политика фиксируются при приёме запроса
def test_a_deadline_moved_after_the_acceptance_does_not_make_the_submission_late():
    env = attempt_setup()
    set_due(env, hours(1))
    env, ref, op = submitting(env)
    set_due(env, hours(-1), number=1)

    commands.complete_submit(service(), op.uuid, {"snapshot": str(ready_snapshot(attempt_environment(ref)).uuid)})

    sub = Submission.objects.get()
    assert sub.is_late is False
    assert sub.due_at is not None and sub.accepted_at <= sub.due_at


# F-SUB-05: преподаватель другого потока не видит отправку, даже если студент учится и у него
def test_a_teacher_of_another_offering_of_the_same_student_does_not_review():
    env, ref, _ = submitting()
    sub = make_submission(ref)
    other = make_offering(group_ids=list(env.offering.group_uuids))
    stranger = make_teacher(other)
    request = course_commands.request_join(env.student, make_invite(other, stranger, group=0).code)
    course_commands.approve_join(stranger, [request.uuid])

    assert queries.can_review(stranger, sub.uuid) is False
    with pytest.raises(NotFound):
        queries.get_submission(stranger, sub.uuid)
