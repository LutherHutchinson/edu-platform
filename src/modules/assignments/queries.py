from modules.assignments.exceptions import Forbidden, NotFound
from modules.assignments.models import Submission
from modules.courses import queries as courses


def get_submission(actor, submission):
    """Отправка для владельца и преподавателя области; остальным тот же отказ, что и для неизвестной."""
    row = _row(submission)
    if actor.user_uuid is None or (actor.user_uuid != row.attempt.user_id and not _reviews(actor, row)):
        raise NotFound("submission not found")
    return row.to_ref()


def can_review(actor, submission):
    """Входит ли отправка в область преподавателя; владелец и гость получают False."""
    return _reviews(actor, _row(submission))


def _row(submission):
    row = Submission.objects.select_related("attempt").filter(uuid=submission).first()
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
    raise NotImplementedError


def get_grading_terms(actor, submission):
    raise NotImplementedError
