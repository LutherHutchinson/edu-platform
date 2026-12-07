import logging
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments import snapshots
from modules.environments.contracts import ABANDONED, PREPARING, SNAPSHOT_FAILED
from modules.environments.models import Environment, Snapshot
from shared.actor import ActorContext

log = logging.getLogger(__name__)


def cleanup():
    """Убирает брошенные копии: старые недостроенные и остатки неудачных снимков; готовые не трогает."""
    limits = settings.SNAPSHOTS
    # брошенной копия считается не раньше, чем успеют отработать все шаги живого снимка
    age = max(limits["abandon_s"], limits["queue_s"] + limits["transfer_s"] + limits["copy_s"])
    cutoff = timezone.now() - timedelta(seconds=age)
    for snap in Snapshot.objects.select_related("environment").filter(status=PREPARING, updated_at__lt=cutoff):
        _safely(snapshots.abandon, snap)
    for snap in Snapshot.objects.filter(status__in=(SNAPSHOT_FAILED, ABANDONED)):
        _safely(snapshots.provisioner.drop, snap.db_name)


def recover():
    """Размораживает среды, над которыми давно никто не работает: потерянный unfreeze или умерший процесс."""
    cutoff = timezone.now() - timedelta(seconds=settings.SNAPSHOTS["hold_s"])
    for env in Environment.objects.filter(frozen_by__isnull=False, frozen_at__lt=cutoff):
        token = env.frozen_by
        _safely(_thaw, env, token)


def _thaw(env, token):
    if not snapshots.release(env, token, unless=lambda: _building(env, token)):
        return
    with transaction.atomic():
        audit.record(
            ActorContext(user_uuid=None, correlation_id=uuid4()),
            "environment.unfrozen",
            ObjectRef(ENVIRONMENT, env.uuid),
            "recover",
            {"generation": env.current_generation},
        )


def _building(env, token):
    """Снимок под этим токеном ещё делается: недостроенная копия моложе срока. Операция без копии не держит заморозку:
    ей придёт conflict, когда она дойдёт до работы."""
    return Snapshot.objects.filter(environment=env, token=token, status=PREPARING).exists()


def _safely(call, *args):
    # сбой одной среды не должен останавливать остальные, повтор придёт со следующим запуском
    try:
        call(*args)
    except Exception:
        log.exception("maintenance step failed: step=%s", getattr(call, "__name__", "call"))
