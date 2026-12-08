"""Помощники тестов оценивания: отправки и оценки создаются напрямую, без процесса проверки."""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.utils import timezone

from modules.assessment import commands as assessment
from modules.assessment.models import Grade, GradeRevision
from modules.assignments import commands
from modules.assignments.models import AssignmentVersion, Attempt, Submission, SubmissionArtifact
from modules.courses import queries as courses
from shared.actor import ActorContext, Role

DUE = timezone.now() - timedelta(days=10)


def env_enrollment(env):
    return courses.enrollment_of(env.student, env.student.user_uuid, env.offering.uuid)


def submission_of(env, late=False, accepted_at=None, policy=None, due_at=None, enrollment=True, snapshot=None):
    """Принятая отправка очередной попытки студента; предыдущая считается отправленной."""
    Attempt.objects.filter(user_id=env.student.user_uuid, status="in_progress").update(status="submitted")
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    attempt = Attempt.objects.get(uuid=ref.uuid)
    sub = Submission.objects.create(
        attempt=attempt,
        idempotency_key=uuid4().hex,
        payload_hash="a" * 64,
        accepted_at=accepted_at or timezone.now(),
        enrollment=env_enrollment(env) if enrollment else None,
        engine="postgresql",
        engine_version="18",
        manifest={},
        is_late=late,
        late_policy=policy,
        due_at=due_at,
    )
    if snapshot is not None:
        SubmissionArtifact.objects.create(
            submission=sub, kind="db_snapshot", manifest_entry={"snapshot": str(snapshot)}
        )
    return sub


def graded(env, final="7.00", raw="7.00", penalty="0", late=False, enrollment=None):
    """Отправка с оценкой, у которой одна автоматическая ревизия."""
    sub = submission_of(env, late=late)
    grade = Grade.objects.create(
        submission=sub.uuid, enrollment=enrollment or env_enrollment(env), assignment=env.assignment.uuid
    )
    GradeRevision.objects.create(
        grade=grade, number=1, source="auto", run=uuid4(), raw_score=Decimal(raw), penalty_percent=Decimal(penalty),
        final_score=Decimal(final),
    )  # fmt: skip
    return sub, grade


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def hidden_tests(keys):
    return {k: {"query": f"SELECT 1 AS {k}", "expected": {"columns": [k], "rows": [[1]]}} for k in keys}


def published(env, weights=("3", "7")):
    """Критерии count и sum с заданными весами для версии задания env."""
    keys = ("count", "sum")
    criteria = [{"key": k, "weight": w, "title": f"Критерий {k}"} for k, w in zip(keys, weights, strict=True)]
    version = AssignmentVersion.objects.get(assignment__uuid=env.assignment.uuid).uuid
    return assessment.publish_criteria(env.author, version, criteria, hidden_tests(keys), {})


def outcomes(count=True, total=True, **extra):
    return {
        "count": {"passed": count, "timeout": False, "message": "ок" if count else "не совпало"},
        "sum": {"passed": total, "timeout": False, "message": "ок" if total else "не совпало"},
    } | extra
