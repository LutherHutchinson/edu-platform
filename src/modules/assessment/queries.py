from uuid import UUID

from django.db.models import F

from modules.assessment import criteria as check
from modules.assessment.access import require_content, require_service
from modules.assessment.comparison import matches
from modules.assessment.contracts import (
    ACTIVE,
    COMPLETED,
    CheckRef,
    CriterionResultRef,
    GradeRevisionRef,
    ResultRef,
    ReviewSummary,
)
from modules.assessment.exceptions import Conflict, NotFound, ValidationError
from modules.assessment.models import AssessmentRun, CriteriaVersion, Grade, GradeRevision
from modules.assignments import queries as assignments


def counted_grade(actor, enrollment, assignment):
    """Лучший итог текущих ревизий среди оценок пары, доступных актору; ничего не доступно это None."""
    if not isinstance(enrollment, UUID) or not isinstance(assignment, UUID):
        raise ValidationError("идентификаторы должны быть UUID")
    best = None
    for grade in Grade.objects.filter(enrollment=enrollment, assignment=assignment).order_by("created_at", "id"):
        try:
            assignments.get_submission(actor, grade.submission)
        except NotFound:
            continue
        rev = grade.revisions.get(number=grade.current_revision)
        if best is None or rev.final_score > best.final_score:
            best = rev
    return best.to_grade_ref() if best else None


def get_result(actor, submission):
    """Баллы и публичные сообщения владельцу и преподавателю области; запросов и эталона нет."""
    assignments.get_submission(actor, submission)
    last = AssessmentRun.objects.filter(submission=submission).order_by("-number").first()
    grade = _grade(submission)
    if last is None:
        return ResultRef(submission, None, None, (), grade) if grade else None
    done = AssessmentRun.objects.filter(submission=submission, status=COMPLETED).order_by("-number").first()
    return ResultRef(submission, last.number, last.status, _criteria(done) if done else (), grade, last.failure_kind)


def review_summaries(actor, submissions):
    """{отправка: ReviewSummary} только для отправок из области преподавателя."""
    allowed = assignments.reviewable(actor, submissions)
    runs = AssessmentRun.objects.filter(submission__in=allowed).order_by("number")
    statuses = dict(runs.values_list("submission", "status"))
    current = GradeRevision.objects.filter(grade__submission__in=allowed, number=F("grade__current_revision"))
    scores = dict(current.values_list("grade__submission", "final_score"))
    return {uuid: ReviewSummary(statuses.get(uuid), scores.get(uuid)) for uuid in allowed}


def grade_revisions(actor, submission):
    """История оценки только преподавателю области: в причинах могут быть служебные пометки."""
    if not assignments.can_review(actor, submission):
        raise NotFound("submission not found")
    rows = GradeRevision.objects.filter(grade__submission=submission).order_by("-number")
    return tuple(
        GradeRevisionRef(
            r.number, r.source, r.raw_score, r.penalty_percent, r.final_score, r.reason, r.author, r.created_at
        )
        for r in rows
    )


def published_criteria(actor, assignment_version):
    """Ключи, веса и названия без скрытых тестов; пусто, если критериев нет."""
    require_content(actor)
    row = CriteriaVersion.objects.filter(assignment_version=assignment_version).first()
    return tuple(row.criteria) if row else ()


def same_criteria(actor, assignment_version, criteria, tests, options):
    """Совпадает ли набор с опубликованным; сами тесты наружу не отдаются."""
    require_content(actor)
    row = CriteriaVersion.objects.filter(assignment_version=assignment_version).first()
    if criteria is None or row is None:
        return criteria is None and row is None
    public = check.check_criteria(criteria)
    hidden = check.check_tests(tests, [c["key"] for c in public])
    return check.checksum(public, hidden, check.check_options(options)) == row.checksum


def has_published_criteria(actor, submission):
    """Есть ли критерии для версии задания, закреплённой за доступной актору отправкой."""
    terms = assignments.get_grading_terms(actor, submission)
    return CriteriaVersion.objects.filter(assignment_version=terms.assignment_version).exists()


def _criteria(run):
    results = {r.criterion_key: r for r in run.results.all()}
    return tuple(
        CriterionResultRef(
            c["key"], c["title"], results[c["key"]].passed, results[c["key"]].timed_out,
            results[c["key"]].score, results[c["key"]].public_message,
        )
        for c in run.criteria_version.criteria
    )  # fmt: skip


def _grade(submission):
    grade = Grade.objects.filter(submission=submission).first()
    if grade is None:
        return None
    return grade.revisions.select_related("grade").get(number=grade.current_revision).to_grade_ref()


def get_checks(actor, run):
    """Скрытые запросы активного запуска для службы; эталона здесь нет."""
    row, tests = _active(actor, run)
    return tuple(CheckRef(c["key"], tests[c["key"]]["query"]) for c in row.criteria_version.criteria)


def judge(actor, run, results):
    """Исход по каждому критерию из результатов запросов; сбой инфраструктуры не оценивается."""
    row, tests = _active(actor, run)
    keys = [c["key"] for c in row.criteria_version.criteria]
    if not isinstance(results, dict) or set(results) != set(keys):
        raise ValidationError("результаты: ровно по одному на каждый критерий")
    ordered = row.criteria_version.comparison_options.get("ordered", False)
    return {key: _verdict(tests[key]["expected"], _result(results[key]), ordered) for key in keys}


def _active(actor, run):
    require_service(actor)
    row = AssessmentRun.objects.select_related("criteria_version__test_set").filter(uuid=run).first()
    if row is None:
        raise NotFound("run not found")
    if row.status not in ACTIVE:
        raise Conflict("the run is not active")
    return row, row.criteria_version.test_set.manifest


def _result(item):
    if not isinstance(item, dict) or item.get("status") not in _JUDGED:
        raise ValidationError("результат запроса: статус succeeded, sql_error или cancelled")
    status, code = item["status"], item.get("error_code")
    if status == "cancelled" and code != "timeout":
        raise ValidationError("отмена не по лимиту времени не оценивается")
    if status == "succeeded" and not _table(item):
        raise ValidationError("результат запроса: columns, rows, truncated")
    return item


def _table(item):
    rows, cols = item.get("rows"), item.get("columns")
    return (
        isinstance(cols, list)
        and isinstance(rows, list)
        and type(item.get("truncated")) is bool
        and all(isinstance(r, list) for r in rows)
    )


def _verdict(expected, item, ordered):
    if item["status"] == "cancelled":
        return {"passed": False, "timeout": True, "message": "Превышен лимит времени выполнения"}
    if item["status"] == "sql_error":
        return {"passed": False, "timeout": False, "message": "Запрос завершился ошибкой"}
    if item["truncated"] or not matches(expected, item, ordered):
        return {"passed": False, "timeout": False, "message": "Результат не совпал с ожидаемым"}
    return {"passed": True, "timeout": False, "message": "Проверка пройдена"}


_JUDGED = ("succeeded", "sql_error", "cancelled")
