from uuid import UUID

from django.db.models import F

from modules.assignments.access import require_content
from modules.assignments.contracts import SERVICE, GradingTerms
from modules.assignments.exceptions import Forbidden, NotFound
from modules.assignments.models import AssignmentVersion, Submission
from modules.courses import queries as courses
from shared.headings import heading


def get_submission(actor, submission):
    """Отправка для владельца и преподавателя области; остальным тот же отказ, что и для неизвестной."""
    row = _row(submission)
    if actor.user_uuid is None or (not _owns(actor, row) and not _reviews(actor, row)):
        raise NotFound("submission not found")
    return row.to_ref()


def can_review(actor, submission):
    """Входит ли отправка в область преподавателя; владелец и гость получают False."""
    return _reviews(actor, _row(submission))


def _row(submission):
    row = (
        Submission.objects.select_related(
            "attempt", "attempt__assignment", "attempt__assignment_version", "late_policy__assignment"
        )
        .filter(uuid=submission)
        .first()
    )
    if row is None:
        raise NotFound("submission not found")
    return row


def _reviews(actor, row):
    if actor.user_uuid is None:
        return False
    try:
        return courses.teaches(actor, row.attempt.user_id, row.attempt.offering_id)
    except Forbidden:
        return False


def get_version(actor, assignment_version):
    """Версия задания для роли content с MFA и сервисной роли."""
    if not _is_service(actor):
        require_content(actor)
    row = AssignmentVersion.objects.select_related("assignment").filter(uuid=assignment_version).first()
    if row is None:
        raise NotFound("assignment version not found")
    return row.to_ref()


def assignment_titles(actor, course, uuids):
    """{uuid: название} опубликованных заданий курса, без условия; доступ по расписанию проверяет workflow."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    rows = AssignmentVersion.objects.filter(
        assignment__uuid__in=uuids, assignment__course__uuid=course, number=F("assignment__current_version")
    )
    rows = rows.values_list("assignment__uuid", "statement", "assignment__slug")
    return {uuid: heading(statement, slug) for uuid, statement, slug in rows}


def get_grading_terms(actor, submission):
    """Условия оценки отправки владельцу, преподавателю области и сервису; остальным отказ как для неизвестной."""
    row = _row(submission)
    if not _is_service(actor) and not _owns(actor, row) and not _reviews(actor, row):
        raise NotFound("submission not found")
    attempt = row.attempt
    policy = row.late_policy.to_ref() if row.late_policy else None
    return GradingTerms(
        row.uuid,
        attempt.assignment.uuid,
        attempt.assignment_version.uuid,
        attempt.assignment_version.max_score,
        row.accepted_at,
        row.due_at,
        policy,
        row.enrollment,
        attempt.user_id,
        _snapshot_of(row),
    )


def _is_service(actor):
    return actor.user_uuid is None and actor.has_role(SERVICE)


def _owns(actor, row):
    return actor.user_uuid is not None and actor.user_uuid == row.attempt.user_id


def _snapshot_of(row):
    art = row.artifacts.filter(kind="db_snapshot").first()
    return UUID(art.manifest_entry["snapshot"]) if art else None
