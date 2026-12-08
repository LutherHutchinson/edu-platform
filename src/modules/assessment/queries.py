from uuid import UUID

from modules.assessment.exceptions import NotFound, ValidationError
from modules.assessment.models import Grade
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
    raise NotImplementedError
