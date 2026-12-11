"""Страница практики: условие из assignments, доступ и срок из courses, база из environments, запуск из execution."""

import json
from uuid import uuid4

from django.utils import timezone

from modules.assignments import commands as attempts
from modules.assignments import queries as assignments
from modules.assignments.contracts import IN_PROGRESS, SUBMITTED
from modules.assignments.exceptions import Closed, Conflict, VersionConflict
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.environments import queries as environments
from modules.environments.contracts import PROVISIONING, READY, RESETTING
from modules.execution import commands as executions
from modules.execution import queries as execution_results
from shared.headings import heading
from shared.markdown import render
from workflows.student import FIRST_HEADING

SLOT = "sql"


def practice_page(actor, offering, assignment):
    """Без попытки условие видно только при открытом доступе, с попыткой и после закрытия."""
    attempt = assignments.get_attempt(actor, offering, assignment)
    statement = attempt.statement if attempt else assignments.get_statement(actor, offering, assignment)
    due = courses.effective_deadlines(actor, actor.user_uuid, offering, [assignment]).get(assignment)
    is_open = _is_open(actor, offering, assignment)
    used = attempt.ref.number if attempt else 0
    # незавершённую попытку продолжают, новую дают только после отправленной
    fresh = attempt is None or attempt.ref.status == SUBMITTED
    database = attempt and _database(actor, attempt)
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
        "draft": attempt and attempt.drafts.get(SLOT),
        "editable": is_open and attempt is not None and attempt.ref.status == IN_PROGRESS,
        "database": database,
        "tables": _tables(actor, attempt) if database == "ready" else {},
        "run_key": uuid4(),
    }


def _tables(actor, attempt):
    refs = environments.catalog(actor, attempt.ref.environment_uuid)
    return {ref.name: list(ref.columns) for ref in refs}


def database_state(actor, offering, assignment):
    return _database(actor, _own_attempt(actor, offering, assignment))


def save_draft(actor, offering, assignment, sql, revision):
    """Возвращает ревизию черновика; повторная отправка того же текста не конфликт."""
    attempt = _writable_attempt(actor, offering, assignment)
    draft = attempt.drafts.get(SLOT)
    if draft and draft.content == sql:
        return draft.revision
    try:
        return attempts.save_answer(actor, attempt.ref.uuid, SLOT, sql, revision).revision
    except VersionConflict:
        # двойное нажатие: параллельный запрос уже сохранил этот же текст
        draft = _own_attempt(actor, offering, assignment).drafts.get(SLOT)
        if draft is None or draft.content != sql:
            raise
        return draft.revision


def run_sql(actor, offering, assignment, sql, key):
    # execution сроков не знает, доступ проверяется здесь
    attempt = _writable_attempt(actor, offering, assignment)
    env = environments.get(actor, attempt.ref.environment_uuid)
    return executions.run(actor, env.uuid, env.generation, sql, None, key)


def result(actor, offering, assignment, execution):
    # отчисленный и чужой адрес получают not_found
    _own_attempt(actor, offering, assignment)
    return execution_results.get(actor, execution)


def table(ref):
    """Строки результата для вывода: NULL остаётся None, составные значения в JSON."""
    return [[_cell(value) for value in row] for row in ref.result.rows]


def _cell(value):
    # иначе шаблон выведет дробь с запятой
    if isinstance(value, float):
        return str(value)
    if isinstance(value, bool | dict | list):
        return json.dumps(value, ensure_ascii=False)
    return value


def _own_attempt(actor, offering, assignment):
    attempt = assignments.get_attempt(actor, offering, assignment)
    if attempt is None:
        raise NotFound("not found")
    return attempt


def _writable_attempt(actor, offering, assignment):
    attempt = _own_attempt(actor, offering, assignment)
    if attempt.ref.status != IN_PROGRESS:
        raise Conflict("attempt does not accept answers")
    if not _is_open(actor, offering, assignment):
        raise Closed("assignment is closed")
    return attempt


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
