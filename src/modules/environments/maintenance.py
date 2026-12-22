import logging
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments import commands, snapshots
from modules.environments.contracts import (
    ABANDONED,
    ARCHIVED,
    CHECK,
    POSTGRESQL,
    PRACTICE,
    PREPARING,
    SNAPSHOT_FAILED,
    SQLITE,
)
from modules.environments.models import Environment, Snapshot
from shared.actor import ActorContext, Role

log = logging.getLogger(__name__)


def cleanup():
    """Убирает брошенные копии: старые недостроенные и остатки неудачных снимков; готовые не трогает."""
    limits = settings.SNAPSHOTS
    # брошенной копия считается не раньше, чем успеют отработать все шаги живого снимка
    age = max(
        limits["abandon_s"], limits["queue_s"] + limits["transfer_s"] + limits["copy_s"] + 2 * limits["checksum_s"]
    )
    cutoff = timezone.now() - timedelta(seconds=age)
    for snap in Snapshot.objects.select_related("environment").filter(status=PREPARING, updated_at__lt=cutoff):
        _safely(snap.environment.uuid, snapshots.abandon, snap)
    # строки неудачных снимков остаются навсегда, в кластер идём только за тем, что там ещё лежит
    dead = Snapshot.objects.filter(status__in=(SNAPSHOT_FAILED, ABANDONED))
    for engine in (POSTGRESQL, SQLITE):
        _drop_leftovers(dead.filter(environment__engine=engine), engine)
    check_cutoff = timezone.now() - timedelta(seconds=limits.get("check_abandon_s", 1800))
    stale_checks = (
        Environment.objects.select_related("workspace")
        .filter(workspace__kind=CHECK, updated_at__lt=check_cutoff)
        .exclude(status=ARCHIVED)
    )
    for env in stale_checks:
        svc = ActorContext(user_uuid=env.workspace.owner_id, correlation_id=uuid4(), roles=(Role("service"),))
        _safely(env.uuid, commands.drop_check_copy, svc, env.uuid)


def _drop_leftovers(dead, engine):
    if not (envs := dict(dead.values_list("db_name", "environment__uuid"))):
        return
    # кластер создаётся только когда есть что убирать: адрес чужого движка не должен ронять уборку
    cluster = snapshots.for_kind(PRACTICE, engine, 1)
    for name in envs.keys() & (_safely(None, cluster.snapshot_leftovers) or set()):
        _safely(envs[name], cluster.drop, name)


def recover():
    """Размораживает среды, над которыми давно никто не работает: потерянный unfreeze или умерший процесс."""
    cutoff = timezone.now() - timedelta(seconds=settings.SNAPSHOTS["hold_s"])
    for env in Environment.objects.filter(frozen_by__isnull=False, frozen_at__lt=cutoff):
        token = env.frozen_by
        _safely(env.uuid, _thaw, env, token, cutoff)


def _thaw(env, token, cutoff):
    def busy():
        # под блокировкой строки: повтор с тем же токеном мог заново отсчитать срок после отбора
        renewed = not Environment.objects.filter(pk=env.pk, frozen_at__lt=cutoff).exists()
        return renewed or _building(env, token)

    if not snapshots.release(env, token, unless=busy):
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


def _safely(environment, call, *args):
    # сбой одной среды не должен останавливать остальные, повтор придёт со следующим запуском
    try:
        return call(*args)
    except Exception as err:
        # текст ошибки и traceback не пишем: в них имена баз и ролей
        step = getattr(call, "__name__", "call")
        log.error("maintenance step failed: step=%s environment=%s error=%s", step, environment, type(err).__name__)
