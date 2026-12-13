from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.utils import timezone

from modules.assessment import criteria as check
from modules.assessment.access import is_service, require_content, require_service
from modules.assessment.contracts import ACTIVE, AUTO, COMPLETED, MANUAL, TECHNICAL_FAILURE
from modules.assessment.exceptions import (
    Conflict,
    CriteriaMissing,
    Forbidden,
    NotFound,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.assessment.models import (
    AssessmentRun,
    CriteriaVersion,
    CriterionResult,
    Grade,
    GradeRevision,
    TestSet,
)
from modules.assessment.scoring import final_score
from modules.assignments import queries as assignments
from modules.audit import commands as audit
from modules.audit.contracts import ASSESSMENT_RUN, CRITERIA_VERSION, GRADE, ObjectRef
from modules.operations import commands as operations
from modules.operations.contracts import Event

SIX = Decimal("0.000001")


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


def start_run(actor, submission):
    """Запуск проверки: сервису повтор доставки даёт тот же запуск, преподавателю новый после сбоя или итога."""
    _uuid(submission)
    if not settings.ASSESSMENT_ENABLED:
        raise Unavailable("assessment is not enabled")
    service = is_service(actor)
    if not service and (actor.user_uuid is None or not assignments.can_review(actor, submission)):
        raise Forbidden("the submission is outside of the teacher area")
    terms = assignments.get_grading_terms(actor, submission)
    with transaction.atomic():
        _lock_checking(submission)
        version = CriteriaVersion.objects.filter(assignment_version=terms.assignment_version).first()
        if version is None:
            raise CriteriaMissing("criteria are not published for this version")
        last = AssessmentRun.objects.filter(submission=submission).order_by("-number").first()
        if last is not None and (service or last.status in ACTIVE):
            if service:
                return last.to_ref()
            raise Conflict("a run is already active")
        try:
            with transaction.atomic():
                run = AssessmentRun.objects.create(
                    submission=submission, number=(last.number if last else 0) + 1, criteria_version=version
                )
        except IntegrityError:
            winner = AssessmentRun.objects.filter(submission=submission).order_by("-number").first()
            if service and winner is not None:
                return winner.to_ref()
            raise Conflict("a run was started concurrently") from None
        data = {"submission": str(submission), "number": run.number, "criteria_version": str(version.uuid)}
        audit.record(actor, "assessment.run_started", ObjectRef(ASSESSMENT_RUN, run.uuid), "запуск проверки", data)
        if not service:
            # исполнителя у перезапуска нет, его подбирает процесс проверки по событию
            _request(actor, run)
    return run.to_ref()


def record_result(actor, run, outputs):
    """Результаты по критериям и автоматическая ревизия; повтор даёт ту же ревизию, ручная остаётся текущей."""
    require_service(actor)
    _uuid(run)
    with transaction.atomic():
        row = _locked_run(run)
        done = GradeRevision.objects.filter(run=row.uuid).select_related("grade").first()
        if row.status == COMPLETED and done is not None:
            return done.to_grade_ref()
        if row.status not in ACTIVE:
            raise Conflict("the run is not active")
        criteria = row.criteria_version.criteria
        parsed = check.check_outcomes(outputs, [c["key"] for c in criteria])
        terms = assignments.get_grading_terms(actor, row.submission)
        if terms.enrollment is None:
            raise Conflict("the submission has no enrollment")
        rev = _record_auto(row, criteria, parsed, terms)
        AssessmentRun.objects.filter(pk=row.pk).update(status=COMPLETED, updated_at=timezone.now())
        data = {"number": rev.number, "final_score": str(rev.final_score), "raw_score": str(rev.raw_score)}
        audit.record(
            actor, "assessment.result_recorded", ObjectRef(ASSESSMENT_RUN, row.uuid), "результат проверки", data
        )
    return rev.to_grade_ref()


def record_failure(actor, run, kind):
    """Технический сбой проверки: оценки нет, запуск можно повторить; после итога сбой не записывается."""
    require_service(actor)
    _uuid(run)
    kind = check.check_failure_kind(kind)
    with transaction.atomic():
        row = _locked_run(run)
        if row.status == COMPLETED:
            raise Conflict("the run is already completed")
        if row.status != TECHNICAL_FAILURE:
            fields = {"status": TECHNICAL_FAILURE, "failure_kind": kind, "updated_at": timezone.now()}
            AssessmentRun.objects.filter(pk=row.pk).update(**fields)
            audit.record(
                actor, "assessment.failed", ObjectRef(ASSESSMENT_RUN, row.uuid), "сбой проверки", {"kind": kind}
            )
            row.refresh_from_db()
    return row.to_ref()


def grade_manually(actor, submission, raw_score, reason):
    """Первая оценка, когда автопроверка её не выставила; штраф считается так же, как при автопроверке."""
    _uuid(submission)
    reason = check.check_reason(reason)
    if actor.user_uuid is None or not assignments.can_review(actor, submission):
        raise Forbidden("the submission is outside of the teacher area")
    terms = assignments.get_grading_terms(actor, submission)
    if terms.enrollment is None:
        raise Conflict("the submission has no enrollment")
    raw = check.check_score(raw_score, terms.max_score)
    score = final_score(raw, terms.max_score, terms.accepted_at, terms.due_at, terms.late_policy)
    with transaction.atomic():
        _lock_checking(submission)
        last = AssessmentRun.objects.filter(submission=submission).order_by("-number").first()
        # оценка уже есть тоже у завершённого запуска, это конфликт версии ниже
        if last is not None and last.status in ACTIVE:
            raise Conflict("a check is still running")
        row = _grade_of(submission, terms)
        if row.revisions.exists():
            raise VersionConflict("the submission already has a grade")
        rev = GradeRevision.objects.create(
            grade=row,
            number=1,
            source=MANUAL,
            raw_score=raw,
            penalty_percent=score.penalty_percent.quantize(SIX, rounding=ROUND_HALF_UP),
            final_score=score.final,
            reason=reason,
            author=actor.user_uuid,
        )
        data = {"submission": str(submission), "final_score": str(score.final)}
        audit.record(actor, "grade.given", ObjectRef(GRADE, row.uuid), reason, data)
    return rev.to_grade_ref()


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
            number=_next_number(row),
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


def _request(actor, run):
    payload = {"version": 1, "occurred_at": timezone.now().isoformat(), "correlation_id": str(actor.correlation_id)}
    payload |= {"submission": str(run.submission), "run": str(run.uuid), "number": run.number}
    operations.publish(actor, Event("AssessmentRunRequested", payload))


def _locked_run(run):
    row = (
        AssessmentRun.objects.select_for_update(of=("self",))
        .select_related("criteria_version")
        .filter(uuid=run)
        .first()
    )
    if row is None:
        raise NotFound("run not found")
    return row


def _record_auto(run, criteria, parsed, terms):
    weights = {c["key"]: Decimal(c["weight"]) for c in criteria}
    total = sum(weights.values())
    shares = {key: terms.max_score * weights[key] / total if parsed[key]["passed"] else Decimal(0) for key in weights}
    # доли делятся с конечной точностью, их сумма может обогнать максимум на ничтожную величину
    raw = min(sum(shares.values()), terms.max_score)
    score = final_score(raw, terms.max_score, terms.accepted_at, terms.due_at, terms.late_policy)
    grade = _grade_of(run.submission, terms)
    manual_current = GradeRevision.objects.filter(grade=grade, number=grade.current_revision, source=MANUAL).exists()
    rev = GradeRevision.objects.create(
        grade=grade,
        number=_next_number(grade),
        source=AUTO,
        run=run.uuid,
        raw_score=raw.quantize(SIX, rounding=ROUND_HALF_UP),
        penalty_percent=score.penalty_percent.quantize(SIX, rounding=ROUND_HALF_UP),
        final_score=score.final,
    )
    if not manual_current:
        Grade.objects.filter(pk=grade.pk).update(current_revision=rev.number)
    CriterionResult.objects.bulk_create(
        CriterionResult(
            run=run,
            criterion_key=key,
            passed=parsed[key]["passed"],
            timed_out=parsed[key]["timeout"],
            score=shares[key].quantize(SIX, rounding=ROUND_HALF_UP),
            public_message=parsed[key]["message"],
        )
        for key in weights
    )
    return rev


def _grade_of(submission, terms):
    try:
        with transaction.atomic():
            Grade.objects.get_or_create(
                submission=submission, defaults={"enrollment": terms.enrollment, "assignment": terms.assignment}
            )
    except IntegrityError:
        pass
    return Grade.objects.select_for_update().get(submission=submission)


def _lock_checking(submission):
    # запуска и оценки может ещё не быть, строку заблокировать не на чем
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"assessment:{submission}"])


def _next_number(grade):
    return (GradeRevision.objects.filter(grade=grade).aggregate(last=Max("number"))["last"] or 0) + 1


def _uuid(value):
    if not isinstance(value, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    return value
