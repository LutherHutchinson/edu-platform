import logging
from uuid import uuid4

from modules.assignments import commands
from modules.assignments.contracts import IN_PROGRESS, SERVICE, SUBMIT, SUBMIT_ATTEMPTS, SUBMITTED
from modules.assignments.exceptions import NotFound, ValidationError
from modules.assignments.models import Attempt, Submission
from modules.environments import commands as environments
from modules.environments import queries as env_queries
from modules.operations import commands as operations
from modules.operations.contracts import DONE, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed
from shared.actor import ActorContext, Role

log = logging.getLogger(__name__)


def register_kinds():
    """Вид операции отправки регистрируется при старте процесса; повтор безопасен: токены и снимок идемпотентны."""
    operations.register(SUBMIT, run, reconcile, True)


def run(ref, attempt=1, beat=None):
    """Заморозка, снимок, фиксация, разморозка; после последней неудачной доставки попытка снова открыта."""
    row = Attempt.objects.select_related("assignment").filter(submit_operation=ref.uuid).first()
    # от операции уже отказались или попытку взяла новая отправка: среду не трогаем
    if row is None or row.status == IN_PROGRESS:
        raise HandlerFailed("superseded")
    if row.status == SUBMITTED:
        return str(row.submission.uuid)
    # workflow действует от имени владельца: команды среды разрешены только ему
    owner = ActorContext(user_uuid=row.user_id, correlation_id=uuid4())
    try:
        sub = _submit(owner, row, ref.uuid)
    except (ValidationError, NotFound) as err:
        code = "snapshot_refused" if isinstance(err, ValidationError) else "environment_missing"
        _give_up(owner, row, ref.uuid, code)
        raise HandlerFailed(code) from err
    except Exception as err:
        if attempt >= SUBMIT_ATTEMPTS:
            _give_up(owner, row, ref.uuid, "submit_failed")
            raise HandlerFailed("submit_failed") from err
        raise
    _release(owner, row, ref.uuid)
    return str(sub.uuid)


def reconcile(ref):
    found = Submission.objects.filter(attempt__submit_operation=ref.uuid).first()
    return Outcome(DONE, str(found.uuid)) if found else Outcome(NOT_DONE)


def _submit(owner, row, token):
    box = env_queries.get(owner, row.environment_id)
    environments.freeze(owner, box.uuid, box.generation, token)
    snap = environments.snapshot(owner, box.uuid, token)
    return commands.complete_submit(_service(), token, {"snapshot": str(snap.uuid)})


def _give_up(owner, row, token, code):
    commands.fail_submit(_service(), token, code)
    _release(owner, row, token)


def _release(owner, row, token):
    try:
        environments.unfreeze(owner, row.environment_id, token)
    except Exception:
        # заморозку заберёт recover, на исход отправки это не влияет
        log.exception("failed to unfreeze after a submit: attempt=%s", row.uuid)


def _service():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role(SERVICE),))
