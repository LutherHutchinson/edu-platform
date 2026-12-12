import logging
from uuid import UUID, uuid4

from modules.environments import snapshots
from modules.environments.exceptions import ValidationError
from modules.environments.models import Environment, Snapshot
from modules.environments.provisioning import MAX_ATTEMPTS
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed
from shared.actor import ActorContext

log = logging.getLogger(__name__)


def run(ref, attempt=1, beat=None):
    """Снимок под токеном заморозки; после последней неудачной доставки среда размораживается."""
    env, token = _target(ref.key)
    if attempt > MAX_DELIVERIES:
        _give_up(env, token)
        raise HandlerFailed("snapshot_failed")
    snapshots.abandon_unfinished(env, token)
    try:
        snap = snapshots.take_snapshot(ActorContext(user_uuid=None, correlation_id=uuid4()), env, token)
    except snapshots.NotFrozen as err:
        raise HandlerFailed("not_frozen") from err
    except ValidationError as err:
        # слишком большая база не поместится и со второй попытки
        _give_up(env, token)
        raise HandlerFailed("snapshot_refused") from err
    except Exception as err:
        if attempt >= MAX_ATTEMPTS:
            _give_up(env, token)
            raise HandlerFailed("snapshot_failed") from err
        raise
    return str(snap.uuid)


def reconcile(ref):
    env, token = _target(ref.key)
    done = Snapshot.objects.filter(environment=env, token=token, status="ready").first()
    if done:
        return Outcome(DONE, str(done.uuid))
    return Outcome(NOT_DONE)


def _give_up(env, token):
    try:
        snapshots.release(env, token)
    except Exception:
        # заморозку заберёт recover
        log.exception("failed to release the environment after a failed snapshot: environment=%s", env.uuid)


def _target(key):
    _, env, token = key.split(":")
    return Environment.objects.get(uuid=UUID(env)), UUID(token)
