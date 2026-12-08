from uuid import UUID

from django.db import IntegrityError, transaction

from modules.assessment import criteria as check
from modules.assessment.access import require_content
from modules.assessment.contracts import MANUAL
from modules.assessment.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.assessment.models import CriteriaVersion, Grade, GradeRevision, TestSet
from modules.assignments import queries as assignments
from modules.audit import commands as audit
from modules.audit.contracts import CRITERIA_VERSION, GRADE, ObjectRef


def publish_criteria(actor, assignment_version, criteria, tests, options):
    """Неизменяемая версия критериев и скрытый набор тестов; одна на версию задания."""
    require_content(actor)
    _uuid(assignment_version)
    public = check.check_criteria(criteria)
    hidden = check.check_tests(tests, [c["key"] for c in public])
    opts = check.check_options(options)
    with transaction.atomic():
        assignments.get_version(actor, assignment_version)
        try:
            with transaction.atomic():
                row = CriteriaVersion.objects.create(
                    assignment_version=assignment_version,
                    criteria=public,
                    comparison_options=opts,
                    checksum=check.checksum(public, hidden, opts),
                )
        except IntegrityError as err:
            raise Conflict("criteria are already published for this version") from err
        TestSet.objects.create(criteria_version=row, manifest=hidden)
        data = {"assignment_version": str(assignment_version), "criteria": len(public), "checksum": row.checksum}
        audit.record(actor, "criteria.published", ObjectRef(CRITERIA_VERSION, row.uuid), "публикация критериев", data)
    return row.to_ref()


def revise_grade(actor, grade, final_score, reason, expected_number):
    """Ручная ревизия: прежняя остаётся, балл и штраф переносятся; из двух одновременных вторая даёт конфликт."""
    _uuid(grade)
    reason = check.check_reason(reason)
    if type(expected_number) is not int or expected_number < 1:
        raise ValidationError("expected_number: целое число от 1")
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    with transaction.atomic():
        row = Grade.objects.select_for_update().filter(uuid=grade).first()
        if row is None:
            raise NotFound("grade not found")
        if not assignments.can_review(actor, row.submission):
            raise Forbidden("the grade is outside of the teacher area")
        final = check.check_score(final_score, assignments.get_grading_terms(actor, row.submission).max_score)
        if expected_number != row.current_revision:
            raise VersionConflict("grade was changed")
        current = GradeRevision.objects.get(grade=row, number=row.current_revision)
        rev = GradeRevision.objects.create(
            grade=row,
            number=current.number + 1,
            source=MANUAL,
            raw_score=current.raw_score,
            penalty_percent=current.penalty_percent,
            final_score=final,
            reason=reason,
            author=actor.user_uuid,
        )
        Grade.objects.filter(pk=row.pk).update(current_revision=rev.number)
        data = {"number": rev.number, "previous_final": str(current.final_score), "final_score": str(final)}
        audit.record(actor, "grade.revised", ObjectRef(GRADE, row.uuid), reason, data)
    return rev.to_grade_ref()


def _uuid(value):
    if not isinstance(value, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    return value


def start_run(actor, submission):
    raise NotImplementedError


def record_result(actor, run, outputs):
    raise NotImplementedError


def record_failure(actor, run, kind):
    raise NotImplementedError
