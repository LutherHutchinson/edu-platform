from uuid import UUID

from modules.assessment.contracts import COMPLETED, CriterionResultRef, ResultRef
from modules.assessment.exceptions import NotFound, ValidationError
from modules.assessment.models import AssessmentRun, Grade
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
    if last is None:
        return None
    done = AssessmentRun.objects.filter(submission=submission, status=COMPLETED).order_by("-number").first()
    return ResultRef(submission, last.number, last.status, _criteria(done) if done else (), _grade(submission))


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
    raise NotImplementedError


def judge(actor, run, results):
    raise NotImplementedError
