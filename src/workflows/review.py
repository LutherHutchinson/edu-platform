"""Проверка работ преподавателем."""

from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.utils.html import escape
from django.utils.safestring import mark_safe

from modules.assessment import commands as grading
from modules.assessment import queries as assessment
from modules.assessment.contracts import ACTIVE, TECHNICAL_FAILURE
from modules.assignments import queries as assignments
from modules.assignments.exceptions import NotFound, ValidationError
from modules.courses import queries as courses
from modules.identity import queries as identity
from shared.highlight import highlight
from workflows.assessment import failure_note


def list_page(actor, offering, page, assignment=""):
    chosen = _assignment(assignment)
    found = assignments.review_queue(actor, offering, chosen, page)
    names = _names(actor, [i.student for i in found.items])
    options = assignments.review_assignments(actor, offering)
    titles = _titles(actor, offering, options)
    summaries = assessment.review_summaries(actor, [i.submission for i in found.items])
    rows = [
        (i, names.get(i.student, ""), titles.get(i.assignment, ""), summaries.get(i.submission)) for i in found.items
    ]
    return {
        "offering": offering,
        "rows": rows,
        "page": found.page,
        "has_next": found.has_next,
        "assignments": sorted(titles.items(), key=lambda t: t[1]),
        "chosen": chosen,
    }


def _assignment(text):
    if not text:
        return None
    try:
        return UUID(text)
    except ValueError:
        raise NotFound("assignment not found") from None


def submission_page(actor, offering, submission):
    item = assignments.review_item(actor, offering, submission)
    ref = assignments.get_submission(actor, submission)
    result = assessment.get_result(actor, submission)
    revisions = assessment.grade_revisions(actor, submission)
    terms = assignments.get_grading_terms(actor, submission)
    checking = result is not None and result.status in ACTIVE
    graded = result is not None and result.grade is not None
    names = _names(actor, [item.student, *(r.author for r in revisions if r.author)])
    return {
        "offering": offering,
        "item": item,
        "student": names.get(item.student, ""),
        "title": _titles(actor, offering, [item.assignment]).get(item.assignment, ""),
        "solution": _solution(ref),
        "max_score": terms.max_score,
        "result": result,
        "checking": checking,
        "gradable": not graded and not checking and terms.enrollment is not None,
        "check_failed": result is not None and result.status == TECHNICAL_FAILURE,
        "failure_note": failure_note(result.failure_kind) if result is not None else "",
        "history": [(r, names.get(r.author, "")) for r in revisions],
    }


def set_grade(actor, offering, submission, final_score, reason, expected_number):
    assignments.review_item(actor, offering, submission)
    # номер 0 шлёт форма первой оценки, там вводят балл за решение, а не итог
    if expected_number == "0":
        grading.grade_manually(actor, submission, _score(final_score), reason)
        return
    result = assessment.get_result(actor, submission)
    if result is None or result.grade is None:
        raise NotFound("grade not found")
    if not expected_number.isdecimal() or len(expected_number) > 6:
        raise ValidationError("Страница устарела, откройте работу заново")
    grading.revise_grade(actor, result.grade.uuid, _score(final_score), reason, int(expected_number))


def _score(text):
    text = text.strip().replace(",", ".")
    try:
        score = Decimal(text) if len(text) <= 10 else None
    except InvalidOperation:
        score = None
    if score is None or not score.is_finite():
        raise ValidationError("балл: число")
    return score


def _names(actor, users):
    return {u.uuid: u.full_name for u in identity.get_users(actor, users)}


def _titles(actor, offering, uuids):
    return assignments.assignment_titles(actor, courses.course_of(actor, offering), uuids)


def _solution(ref):
    """Решение студента по слотам: подсветка сама экранирует текст, иначе экранируем здесь."""
    slots = next((a.entry["slots"] for a in ref.artifacts if a.kind == "code"), {})
    return [mark_safe(highlight(text, ref.engine, "") or escape(text)) for _, text in sorted(slots.items())]
