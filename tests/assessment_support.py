"""Помощники тестов оценивания: отправки и оценки создаются напрямую, без процесса проверки."""

from decimal import Decimal
from uuid import uuid4

from django.utils import timezone

from modules.assessment.models import Grade, GradeRevision
from modules.assignments import commands
from modules.assignments.models import Attempt, Submission


def submission_of(env, late=False, accepted_at=None, policy=None, due_at=None):
    """Принятая отправка очередной попытки студента; предыдущая считается отправленной."""
    Attempt.objects.filter(user_id=env.student.user_uuid, status="in_progress").update(status="submitted")
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    attempt = Attempt.objects.get(uuid=ref.uuid)
    return Submission.objects.create(
        attempt=attempt,
        idempotency_key=uuid4().hex,
        payload_hash="a" * 64,
        accepted_at=accepted_at or timezone.now(),
        engine="postgresql",
        engine_version="18",
        manifest={},
        is_late=late,
        late_policy=policy,
        due_at=due_at,
    )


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


def env_enrollment(env):
    from modules.courses import queries as courses

    return courses.enrollment_of(env.student, env.student.user_uuid, env.offering.uuid)
