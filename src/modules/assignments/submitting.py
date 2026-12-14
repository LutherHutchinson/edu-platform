from uuid import uuid4

from modules.assignments import commands
from modules.assignments.contracts import IN_PROGRESS, SERVICE, SUBMIT, SUBMIT_ATTEMPTS, SUBMITTED
from modules.assignments.exceptions import NotFound, ValidationError
from modules.assignments.models import Attempt, Submission
from modules.environments import commands as environments
from modules.environments import queries as env_queries
from modules.environments.exceptions import Busy, SessionOpen
from modules.operations import commands as operations
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed
from shared.actor import ActorContext, Role


def register_kinds():
    """Вид операции отправки регистрируется при старте процесса; повтор безопасен: токены и снимок идемпотентны."""
    operations.register(SUBMIT, run, reconcile, True)


def run(ref, attempt=1, beat=None):
    """Заморозка, снимок, фиксация, разморозка; после последней неудачной доставки попытка снова открыта."""
    row = Attempt.objects.select_related("assignment").filter(submit_operation=ref.uuid).first()
    if row is None:
        raise HandlerFailed("superseded")
    owner = _owner(row)
    if row.status == IN_PROGRESS:
        _unfreeze(owner, row, ref.uuid)
        raise HandlerFailed("superseded")
    if row.status == SUBMITTED:
        sub = row.submission
    elif attempt > MAX_DELIVERIES:
        _give_up(owner, row, ref.uuid, "submit_failed")
        raise HandlerFailed("submit_failed")
    else:
        try:
            sub = _submit(owner, row, ref.uuid)
        except (ValidationError, NotFound) as err:
            code = "snapshot_refused" if isinstance(err, ValidationError) else "environment_missing"
            _give_up(owner, row, ref.uuid, code)
            raise HandlerFailed(code) from err
        except SessionOpen as err:
            # повтор доставки ничего не даст, пока студент сам не завершит транзакцию
            _give_up(owner, row, ref.uuid, "session_open")
            raise HandlerFailed("session_open") from err
        except Busy:
            # копию строит другой процесс: доставка повторится, отправку этим не проваливаем
            raise
        except Exception as err:
            if attempt >= SUBMIT_ATTEMPTS:
                _give_up(owner, row, ref.uuid, "submit_failed")
                raise HandlerFailed("submit_failed") from err
            raise
    # Если разморозка не подтверждена, sweeper повторит её без новой отправки
    _unfreeze(owner, row, ref.uuid)
    return str(sub.uuid)


def reconcile(ref):
    found = Submission.objects.select_related("attempt").filter(attempt__submit_operation=ref.uuid).first()
    if found is None:
        return Outcome(NOT_DONE)
    row = found.attempt
    _unfreeze(_owner(row), row, ref.uuid)
    return Outcome(DONE, str(found.uuid))


def _submit(owner, row, token):
    box = env_queries.get(owner, row.environment_id)
    environments.freeze(owner, box.uuid, box.generation, token)
    snap = environments.snapshot(owner, box.uuid, token)
    return commands.complete_submit(_service(), token, {"snapshot": str(snap.uuid)})


def _give_up(owner, row, token, code):
    commands.fail_submit(_service(), token, code)
    _unfreeze(owner, row, token)


def _unfreeze(owner, row, token):
    try:
        environments.unfreeze(owner, row.environment_id, token)
    except NotFound:
        # Если среды больше нет, удерживать операцию ради разморозки незачем
        return


def _owner(row):
    # Команды среды разрешены только её владельцу
    return ActorContext(user_uuid=row.user_id, correlation_id=uuid4())


def _service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role(SERVICE),))
