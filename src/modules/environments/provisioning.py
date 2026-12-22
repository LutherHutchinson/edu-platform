import hashlib
import logging
from uuid import uuid4

from django.db.models import F
from django.db.models.functions import Now

from modules.environments.contracts import FAILED, PROJECT, PROVISIONING, READY, RESETTING
from modules.environments.models import Environment, EnvironmentCatalog, EnvironmentGeneration
from modules.environments.provisioner import for_kind
from modules.operations import commands as operations
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed
from shared.actor import ActorContext, Role

PROVISION = "environments.provision"
DROP = "environments.drop"
SNAPSHOT = "environments.snapshot"
CHECK_TEMPLATE = "environments.check_template"
# после этого числа неудачных попыток среда объявляется failed и ждёт сброса
MAX_ATTEMPTS = 3
log = logging.getLogger(__name__)


def register_kinds():
    """Виды операций регистрируются при старте процесса; все идемпотентны, повтор безопасен."""
    # снимки и проверка шаблонов сами берут MAX_ATTEMPTS отсюда, поэтому подключаются позже
    from modules.environments import snapshotting, template_check

    operations.register(PROVISION, provision, reconcile_provision, True)
    operations.register(DROP, drop, reconcile_drop, True)
    operations.register(SNAPSHOT, snapshotting.run, snapshotting.reconcile, True)
    operations.register(CHECK_TEMPLATE, template_check.run, template_check.reconcile, True)


def provision(ref, attempt=1, beat=None):
    gen = _generation(ref.key, "provision:")
    if _cluster(gen).ready(gen.db_name):
        return _open(gen)
    if attempt > MAX_DELIVERIES:
        _mark(gen, FAILED, (PROVISIONING, RESETTING))
        raise HandlerFailed("provision_failed")
    try:
        _build(gen)
    except Exception as err:
        if attempt >= MAX_ATTEMPTS:
            _mark(gen, FAILED, (PROVISIONING, RESETTING))
            raise HandlerFailed("provision_failed") from err
        raise
    return _open(gen)


def reconcile_provision(ref):
    gen = _generation(ref.key, "provision:")
    if _cluster(gen).ready(gen.db_name):
        return Outcome(DONE, _open(gen))
    return Outcome(NOT_DONE)


def drop(ref, attempt=1, beat=None):
    gen = _generation(ref.key, "drop:")
    _cluster(gen).drop(gen.db_name)
    return "dropped"


def reconcile_drop(ref):
    gen = _generation(ref.key, "drop:")
    if _cluster(gen).exists(gen.db_name):
        return Outcome(NOT_DONE)
    return Outcome(DONE, "dropped")


def _build(gen):
    if gen.restored_from_id:
        _cluster(gen).restore(gen.restored_from.db_name, gen.db_name)
    else:
        _cluster(gen).create(gen.db_name, gen.environment.template.init_script)


def _open(gen):
    """Среда открывается, только если это её текущее поколение; устаревшая база сносится."""
    _save_catalog(gen)
    if (
        _mark(gen, READY, (PROVISIONING, RESETTING))
        or Environment.objects.filter(pk=gen.environment_id, current_generation=gen.number, status=READY).exists()
    ):
        _retire_older(gen)
        return "ready"
    # база проекта могла остаться последней рабочей: прежние поколения убирает _retire_older после ready нового
    if gen.environment.workspace.kind != PROJECT:
        _cluster(gen).drop(gen.db_name)
    return "stale"


def _retire_older(gen):
    """У проекта прежние поколения живут до готовности нового: так сбой восстановления не стирает базу."""
    if gen.environment.workspace.kind != PROJECT:
        return
    service = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))
    older = EnvironmentGeneration.objects.filter(environment=gen.environment, number__lt=gen.number)
    for old in older:
        key = f"drop:{old.uuid}"
        operations.begin(service, DROP, key, hashlib.sha256(key.encode()).hexdigest())


def _save_catalog(gen):
    """Подсказки не обязательны: без каталога среда всё равно открывается."""
    try:
        if EnvironmentCatalog.objects.filter(generation=gen).exists():
            return
        tables = _cluster(gen).catalog(gen.db_name)
        EnvironmentCatalog.objects.get_or_create(generation=gen, defaults={"tables": tables})
    except Exception as err:
        # миграция и код выкатываются не одним шагом, из-за подсказок среда не должна стать failed
        log.warning("catalog was not saved: generation=%s error=%s", gen.uuid, type(err).__name__)


def _mark(gen, status, current):
    return Environment.objects.filter(pk=gen.environment_id, current_generation=gen.number, status__in=current).update(
        status=status, version=F("version") + 1, updated_at=Now()
    )


def _cluster(gen):
    env = gen.environment
    return for_kind(env.workspace.kind, env.engine, gen.number)


def _generation(key, prefix):
    uuid = key.removeprefix(prefix)
    return EnvironmentGeneration.objects.select_related(
        "environment__template", "environment__workspace", "restored_from"
    ).get(uuid=uuid)
