import logging
import time
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from django.conf import settings

from modules.assessment import commands as assessment
from modules.assessment import queries as checks
from modules.assessment.contracts import COMPLETED, TECHNICAL_FAILURE
from modules.assessment.exceptions import CriteriaMissing
from modules.assignments import queries as assignments
from modules.assignments.contracts import SERVICE
from modules.environments import commands as environments
from modules.environments import queries as env_queries
from modules.environments.contracts import ENGINE_VERSIONS, FAILED, READY, SQLITE
from modules.execution import commands as execution
from modules.execution import queries as jobs
from modules.execution.contracts import FINAL
from modules.operations import commands as operations
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, UNDETERMINED, Outcome
from modules.operations.exceptions import Conflict as OperationConflict
from shared.actor import ActorContext, Role

log = logging.getLogger(__name__)

KIND = "assessment.check"
CONSUMER = "assessment.start"
RESTART_CONSUMER = "assessment.restart"
EVENT = "SubmissionAccepted"
RESTART_EVENT = "AssessmentRunRequested"
ATTEMPTS = 3
# секунды: копия снимка строится в кластере, запрос идёт до лимита runner
READY_WAIT = 120
# копия проверок делается не чаще CHECK_COPY_MIN_INTERVAL и сама занимает время
COPY_WAIT = 600
JOB_WAIT = 60
SUPERSEDED = "superseded"
_registered = False


class NotReady(Exception):
    """Копия не стала готовой за отведённое время; следующая доставка начнёт ожидание заново."""


class CopyFailed(Exception):
    pass


class Superseded(Exception):
    """Операцию перехватили, пока обработчик ждал: исход решает новая попытка."""


FAILURE_NOTES = {
    "engine_version_mismatch": (
        "Автоматическая проверка отложена: версия СУБД в системе изменилась после отправки. "
        "Решение принимает преподаватель."
    ),
}


def failure_note(kind):
    """Объяснение для людей; внутренний вид сбоя наружу не выводится."""
    return FAILURE_NOTES.get(kind, "")


def pause(seconds):
    time.sleep(seconds)


def register():
    """Вид операции и подписка регистрируются при старте воркера; повторный вызов ничего не делает."""
    global _registered
    if _registered:
        return
    operations.register(KIND, run, reconcile, True)
    operations.subscribe(EVENT, CONSUMER, on_accepted)
    operations.subscribe(RESTART_EVENT, RESTART_CONSUMER, on_restart)
    _registered = True


def on_accepted(event_id, payload):
    """Операция проверки по ключу отправки: повтор события не создаёт вторую."""
    if not settings.ASSESSMENT_ENABLED:
        return
    key = f"check:{payload['submission']}"
    operations.begin(_service(), KIND, key, sha256(key.encode()).hexdigest())


def on_restart(event_id, payload):
    """Перезапуск преподавателем исполняется операцией со своим ключом по номеру запуска."""
    if not settings.ASSESSMENT_ENABLED:
        return
    key = f"check:{payload['submission']}"
    # первый запуск принадлежит операции отправки, даже если его начал преподаватель
    if payload["number"] > 1:
        key += f":{payload['number']}"
    operations.begin(_service(), KIND, key, sha256(key.encode()).hexdigest())


def _submission(ref):
    return UUID(ref.key.split(":")[1])


def _number(ref):
    parts = ref.key.split(":")
    return int(parts[2]) if len(parts) > 2 else 1


def run(ref, attempt=1, beat=None):
    """Копия снимка, скрытые запросы на runner, сравнение, оценка; сбой инфраструктуры оценки не даёт."""
    submission = _submission(ref)
    svc = _service()
    started = assessment.start_run(svc, submission)
    if started.number > _number(ref):
        return SUPERSEDED
    if started.status in (COMPLETED, TECHNICAL_FAILURE):
        return started.status
    terms = assignments.get_grading_terms(svc, submission)
    # копия принадлежит студенту, но видит её и пишет в неё только служба проверки
    owner = ActorContext(user_uuid=terms.user, correlation_id=uuid4(), roles=(Role(SERVICE),))
    if attempt > MAX_DELIVERIES:
        return _fail(svc, owner, started.uuid, "internal_error", beat)
    if ENGINE_VERSIONS.get(terms.engine) != terms.engine_version:
        # версия образа сменилась после отправки: оценки нет, перепроверку решает преподаватель
        return _fail(svc, owner, started.uuid, "engine_version_mismatch", beat)
    if terms.snapshot is None:
        return _fail(svc, owner, started.uuid, "no_snapshot", beat)
    try:
        if terms.engine == SQLITE:
            return _check_in_copy(svc, owner, started.uuid, attempt, terms, beat)
        return _check(svc, owner, started.uuid, attempt, terms, beat)
    except CopyFailed:
        return _fail(svc, owner, started.uuid, "copy_unavailable", beat)
    except Superseded:
        raise
    except Exception as err:
        if attempt < ATTEMPTS:
            raise
        kind = "copy_unavailable" if isinstance(err, NotReady) else "internal_error"
        log.error("assessment gave up: run=%s kind=%s error=%s", started.uuid, kind, type(err).__name__)
        return _fail(svc, owner, started.uuid, kind, beat)


def reconcile(ref):
    """Итог читается из запуска; запуск создаётся, если его ещё не было, и это безопасно."""
    try:
        last = assessment.start_run(_service(), _submission(ref))
    except CriteriaMissing:
        # не ошибка сверки: операция ждёт публикации критериев и тогда уйдёт на повтор
        return Outcome(UNDETERMINED)
    if last.number > _number(ref):
        return Outcome(DONE, SUPERSEDED)
    if last.status in (COMPLETED, TECHNICAL_FAILURE):
        return Outcome(DONE, last.status)
    return Outcome(NOT_DONE)


def _check(svc, owner, run_uuid, attempt, terms, beat):
    end = time.monotonic() + COPY_WAIT
    while True:
        with environments.check_copy(owner, terms.snapshot) as ready:
            if ready:
                return _check_in_copy(svc, owner, run_uuid, attempt, terms, beat)
        if time.monotonic() > end:
            raise NotReady
        _tick(beat, 1)


def _check_in_copy(svc, owner, run_uuid, attempt, terms, beat):
    # своя среда на каждую доставку: после подмены копии от прежней остаётся запись без базы
    box = environments.create_check_copy(owner, terms.snapshot, uuid5(run_uuid, str(attempt)))
    try:
        if (box.engine, box.engine_version) != (terms.engine, terms.engine_version):
            return _fail(svc, owner, run_uuid, "engine_version_mismatch", beat)
        _wait_ready(owner, box.uuid, beat)
        outputs = {}
        for item in checks.get_checks(svc, run_uuid):
            out = _query(owner, box, f"assessment:{box.uuid}:{item.key}", item.query, beat)
            if out == "engine_mismatch":
                return _fail(svc, owner, run_uuid, "engine_version_mismatch", beat)
            if out is None:
                return _fail(svc, owner, run_uuid, "runner_unavailable", beat)
            outputs[item.key] = out
        assessment.record_result(svc, run_uuid, checks.judge(svc, run_uuid, outputs))
        return COMPLETED
    finally:
        _drop(owner, box.uuid)


def _wait_ready(owner, box, beat):
    end = time.monotonic() + READY_WAIT
    while True:
        status = env_queries.get(owner, box).status
        if status == READY:
            return
        if status == FAILED:
            raise CopyFailed
        if time.monotonic() > end:
            raise NotReady
        _tick(beat, 1)


def _query(owner, box, key, sql, beat):
    """Результат в формате judge; None, если исход неизвестен или runner не принял запрос."""
    job = execution.run(owner, box.uuid, box.generation, sql, None, key)
    end = time.monotonic() + JOB_WAIT
    while job.status not in FINAL:
        if time.monotonic() > end:
            return None
        _tick(beat, 0.2)
        job = jobs.get(owner, job.uuid)
    if job.status == "infra_error" or job.result is None:
        if job.result is not None and job.result.error_code == "engine_mismatch":
            return "engine_mismatch"
        return None
    res = job.result
    return {
        "status": job.status,
        "columns": res.columns,
        "rows": res.rows,
        "truncated": res.truncated,
        "error_code": res.error_code,
    }


def _tick(beat, seconds):
    pause(seconds)
    _confirm(beat)


def _confirm(beat):
    if beat is None:
        return
    try:
        beat()
    except OperationConflict as err:
        raise Superseded from err


def _fail(svc, owner, run_uuid, kind, beat):
    # перехват мог случиться после последнего такта; свежий пульс ещё и не даст отнять операцию во время записи
    _confirm(beat)
    assessment.record_failure(svc, run_uuid, kind)
    return TECHNICAL_FAILURE


def _drop(owner, box):
    try:
        environments.drop_check_copy(owner, box)
    except Exception:
        # на оценку не влияет; оставшуюся копию уберёт уборка сред
        log.exception("failed to drop a check copy: environment=%s", box)


def _service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role(SERVICE),))
