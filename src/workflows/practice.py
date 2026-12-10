"""Страница практики: условие из assignments, доступ и срок из courses, база из environments."""

from django.utils import timezone

from modules.assignments import commands as attempts
from modules.assignments import queries as assignments
from modules.assignments.contracts import SUBMITTED
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.environments import queries as environments
from modules.environments.contracts import PROVISIONING, READY, RESETTING
from shared.headings import heading
from shared.markdown import render
from workflows.student import FIRST_HEADING


def practice_page(actor, offering, assignment):
    """Без попытки условие видно только при открытом доступе, с попыткой и после закрытия."""
    attempt = assignments.get_attempt(actor, offering, assignment)
    statement = attempt.statement if attempt else assignments.get_statement(actor, offering, assignment)
    due = courses.effective_deadlines(actor, actor.user_uuid, offering, [assignment]).get(assignment)
    is_open = _is_open(actor, offering, assignment)
    used = attempt.ref.number if attempt else 0
    # незавершённую попытку продолжают, новую дают только после отправленной
    fresh = attempt is None or attempt.ref.status == SUBMITTED
    return {
        "offering": offering,
        "assignment": assignment,
        "title": heading(statement.statement, "Практика"),
        "html": FIRST_HEADING.sub("", render(statement.statement)),
        "due_at": due and due.due_at,
        "is_open": is_open,
        "attempt": attempt,
        "used": used,
        "max_attempts": statement.max_attempts,
        "can_start": is_open and fresh and used < statement.max_attempts,
        "database": attempt and _database(actor, attempt),
    }


def database_state(actor, offering, assignment):
    attempt = assignments.get_attempt(actor, offering, assignment)
    if attempt is None:
        raise NotFound("not found")
    return _database(actor, attempt)


def start(actor, offering, assignment):
    attempts.start_attempt(actor, offering, assignment)


def _database(actor, attempt):
    status = environments.get(actor, attempt.ref.environment_uuid).status
    if status == READY:
        return "ready"
    return "preparing" if status in (PROVISIONING, RESETTING) else "unavailable"


def _is_open(actor, offering, assignment):
    try:
        courses.check_access(actor, actor.user_uuid, offering, Target("assignment", assignment), timezone.now())
    except NotFound:
        return False
    return True
