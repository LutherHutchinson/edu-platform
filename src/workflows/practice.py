"""Страница практики: условие из assignments, доступ и срок из courses, база из environments, запуск из execution."""

import json
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.assessment import queries as assessment
from modules.assessment.contracts import ACTIVE, MANUAL, TECHNICAL_FAILURE
from modules.assignments import commands as attempts
from modules.assignments import queries as assignments
from modules.assignments.contracts import IN_PROGRESS, SUBMITTED, SUBMITTING
from modules.assignments.exceptions import (
    Closed,
    Conflict,
    LateRunRiskChanged,
    Unavailable,
    VersionConflict,
)
from modules.courses import queries as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.contracts import ARCHIVED, POSTGRESQL, PROVISIONING, READY, RESETTING, TEMPLATE
from modules.execution import commands as executions
from modules.execution import queries as execution_results
from modules.execution.contracts import input_error
from modules.execution.exceptions import IdempotencyMismatch
from modules.execution.exceptions import ValidationError as InputRefused
from shared.errors import AppError
from shared.headings import heading
from shared.markdown import render
from workflows.assessment import failure_note
from workflows.student import FIRST_HEADING

SLOT = "sql"
# восстановленная копия бывает чуть больше своего снимка
RESTORE_MARGIN = 2 * 1024 * 1024


class LateRunUnconfirmed(Conflict):
    def __init__(self, risk):
        super().__init__("the run needs a confirmation")
        self.risk = risk


def practice_page(actor, offering, assignment):
    """Без попытки условие видно только при открытом доступе, с попыткой и после закрытия."""
    attempt = assignments.get_attempt(actor, offering, assignment)
    statement = attempt.statement if attempt else assignments.get_statement(actor, offering, assignment)
    due = courses.effective_deadlines(actor, actor.user_uuid, offering, [assignment]).get(assignment)
    is_open = _is_open(actor, offering, assignment)
    used = attempt.ref.number if attempt else 0
    # незавершённую попытку продолжают, новую дают только после отправленной
    fresh = attempt is None or attempt.ref.status == SUBMITTED
    editable = is_open and attempt is not None and attempt.ref.status == IN_PROGRESS
    # до чтения состояния: очищенная база начинает создаваться заново с этого открытия
    if editable:
        env_commands.resume(actor, attempt.ref.environment_uuid)
    database = attempt and _database(actor, attempt)
    session, ran = _activity(actor, attempt) if editable else (None, False)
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
        "editable": editable,
        "reset_to": _reset_plan(actor, attempt)[1] if editable else None,
        "database": database,
        "recreated": editable and not ran and environments.recreated(actor, attempt.ref.environment_uuid),
        "tables": _tables(actor, attempt) if database == "ready" else {},
        "generation": attempt and environments.get(actor, attempt.ref.environment_uuid).generation,
        "run_key": uuid4(),
        "session": session,
        "sessions_enabled": statement.engine == POSTGRESQL,
        "session_ttl": settings.EXECUTION["session_ttl"],
        "submit_key": uuid4(),
        "submission_enabled": submission_enabled(),
        "submission": _submission(actor, offering, assignment, attempt) if attempt else None,
    }


def _tables(actor, attempt):
    refs = environments.catalog(actor, attempt.ref.environment_uuid)
    return {ref.name: list(ref.columns) for ref in refs}


def _activity(actor, attempt):
    """Живая сессия и были ли запуски в текущей базе; у неготовой и замороженной базы нет ни того, ни другого."""
    env = environments.get(actor, attempt.ref.environment_uuid)
    if env.status != READY or env.frozen:
        return None, False
    try:
        session = execution_results.current_session(actor, env.uuid, env.generation)
        return session, execution_results.has_runs(actor, env.uuid, env.generation)
    except Conflict:
        # базу заморозили или сменили между проверкой и запросом: страница всё равно открывается
        return None, False


def open_session(actor, offering, assignment):
    attempt = _writable_attempt(actor, offering, assignment)
    env = environments.get(actor, attempt.ref.environment_uuid)
    failure = None
    with transaction.atomic():
        # замок на попытках: параллельное нажатие дождётся и получит ту же сессию
        attempts.hold_database(actor, attempt.ref.uuid)
        current = execution_results.current_session(actor, env.uuid, env.generation)
        if current:
            return current
        try:
            return executions.open_session(actor, env.uuid, env.generation)
        except AppError as err:
            # отметку о потерянной сессии и аудит откатывать нельзя
            failure = err
    raise failure


def close_session(actor, offering, assignment, session):
    _own_attempt(actor, offering, assignment)
    executions.close_session(actor, session)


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


def prepare_run(actor, offering, assignment, sql, revision, key, confirmed):
    """Сохраняет черновик перед запуском и стирает время прежней отправки, если студент согласился.

    Отказ откатывает и то и другое; возвращает ревизию черновика.
    """
    attempt = _writable_attempt(actor, offering, assignment)
    with transaction.atomic():
        risk = assignments.late_run_risk(actor, attempt.ref.uuid)
        if risk:
            _drop_submit_time(actor, attempt, sql, key, risk, confirmed)
        # после стирания: обратный порядок блокировок даёт взаимную блокировку запусков из соседних заданий
        return save_draft(actor, offering, assignment, sql, revision)


def _drop_submit_time(actor, attempt, sql, key, risk, confirmed):
    # согласие дано на показанное последствие: пока студент читал, могла пройти крайняя дата
    if confirmed != risk:
        raise LateRunUnconfirmed(risk)
    # отказ runner заранее не узнать, остальные причины видны до стирания времени
    if error := input_error(sql, key):
        raise InputRefused(error)
    if execution_results.key_is_used(actor, key):
        raise IdempotencyMismatch("idempotency key is already used")
    env = environments.get(actor, attempt.ref.environment_uuid)
    if env.status != READY or env.frozen:
        raise Conflict("environment is not ready")
    _drop_kept_time(actor, attempt, confirmed)


def _drop_kept_time(actor, attempt, confirmed):
    try:
        attempts.drop_submit_time(actor, attempt.ref.uuid, confirmed)
    except LateRunRiskChanged as err:
        raise LateRunUnconfirmed(err.risk) from err


def run_sql(actor, offering, assignment, sql, key, session=None):
    # execution сроков не знает, доступ проверяется здесь
    attempt = _writable_attempt(actor, offering, assignment)
    # время могли сохранить снова, пока готовился запуск
    if risk := assignments.late_run_risk(actor, attempt.ref.uuid):
        raise LateRunUnconfirmed(risk)
    env = environments.get(actor, attempt.ref.environment_uuid)
    return executions.run(actor, env.uuid, env.generation, sql, session, key)


def reset_database(actor, offering, assignment, generation, confirmed):
    """Новая база из шаблона, у серии из последней принятой отправки (AC-006-16)."""
    attempt = _writable_attempt(actor, offering, assignment)
    env = environments.get(actor, attempt.ref.environment_uuid)
    with transaction.atomic():
        attempts.hold_database(actor, attempt.ref.uuid)
        # сброс меняет базу так же, как запуск SQL: прежнее время отправки после срока не действует
        if risk := assignments.late_run_risk(actor, attempt.ref.uuid):
            if confirmed != risk:
                raise LateRunUnconfirmed(risk)
            _drop_kept_time(actor, attempt, confirmed)
        source, _ = _reset_plan(actor, attempt)
        env_commands.reset(actor, env.uuid, generation, source)


def _reset_plan(actor, attempt):
    """Из чего соберётся новая база и что об этом сказать студенту."""
    snapshot = assignments.series_snapshot(actor, attempt.ref.uuid)
    if snapshot is None:
        return TEMPLATE, "start"
    ref = environments.snapshot_ref(actor, snapshot)
    # копия сверх квоты не приняла бы ни одного запроса, такую серию начинают с шаблона
    if ref.size > settings.LEARNING_DB_QUOTA - RESTORE_MARGIN:
        return TEMPLATE, "oversized"
    return ref, "submission"


def result(actor, offering, assignment, execution):
    # отчисленный и чужой адрес получают not_found
    _own_attempt(actor, offering, assignment)
    return execution_results.get(actor, execution)


def submission_enabled():
    return settings.SUBMIT_WITH_DB_ENABLED and settings.ASSESSMENT_ENABLED


def submit(actor, offering, assignment, attempt_uuid, sql, revision, key, generation=None):
    attempt = _own_attempt(actor, offering, assignment)
    if attempt.ref.uuid != attempt_uuid:
        raise Conflict("attempt has changed")
    if not submission_enabled():
        raise Unavailable("submission is not enabled")
    # страница открыта с тех пор, как базу очистили: в отправку попала бы пустая
    env = environments.get(actor, attempt.ref.environment_uuid)
    if env.status == ARCHIVED:
        raise Conflict("database was cleaned up")
    # форма открыта до того, как базу пересоздали или сбросили
    if generation is not None and generation != str(env.generation):
        raise Conflict("database was replaced")
    attempts.submit_answer(actor, attempt_uuid, SLOT, sql, revision, key)


def submission_status(actor, offering, assignment):
    attempt = _own_attempt(actor, offering, assignment)
    return _submission(actor, offering, assignment, attempt)


def _submission(actor, offering, assignment, attempt):
    status = attempt.ref.status
    ref = assignments.get_attempt_submission(actor, attempt.ref.uuid)
    result = assessment.get_result(actor, ref.submission) if ref.submission else None
    enrollment = courses.enrollment_of(actor, actor.user_uuid, offering)
    grade = assessment.counted_grade(actor, enrollment, assignment) if enrollment else None
    waiting = (
        ref.submission is not None
        and result is None
        and settings.ASSESSMENT_ENABLED
        and assessment.has_published_criteria(actor, ref.submission)
    )
    # ручную оценку запуск проверки уже не меняет, его статус студента только путает
    manual = result is not None and result.grade is not None and result.grade.source == MANUAL
    check_failed = not manual and result is not None and result.status == TECHNICAL_FAILURE
    return {
        "manual": manual,
        "sending": status == SUBMITTING and not ref.submission and not ref.failed,
        "sent": ref.submission is not None,
        "failed": ref.failed,
        "waiting": waiting,
        "checking": not manual and result is not None and result.status in ACTIVE,
        "check_failed": check_failed,
        "failure_note": failure_note(result.failure_kind) if check_failed else "",
        "result": result,
        "counted_grade": grade,
    }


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
