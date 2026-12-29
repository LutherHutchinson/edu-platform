import psycopg
from django.db.models import F
from django.db.models.functions import Now

from modules.environments.access import idle_before, owned, require_scheduler
from modules.environments.contracts import (
    ARCHIVE,
    PRACTICE,
    PROJECT,
    READY,
    SANDBOX,
    SNAPSHOT_READY,
    UNCHECKED,
    EnvTarget,
    SavedState,
    TableRef,
    TemplateItem,
    TemplateRef,
)
from modules.environments.exceptions import Conflict, Forbidden, NotFound, Unavailable, VersionConflict
from modules.environments.models import (
    Environment,
    EnvironmentCatalog,
    EnvironmentGeneration,
    EnvironmentTemplate,
    Snapshot,
)
from modules.environments.provisioner import for_kind
from modules.environments.sqlite_provisioner import SqliteError


def get(actor, environment):
    return owned(actor, environment).to_ref()


def find_sandbox(actor, offering, engine):
    """Своя песочница выбранной СУБД или None; ничего не создаёт и не отмечает активность."""
    if actor.user_uuid is None:
        raise Forbidden("only the owner may read an environment")
    env = Environment.objects.filter(
        workspace__owner_id=actor.user_uuid,
        workspace__offering_uuid=offering,
        workspace__kind=SANDBOX,
        workspace__engine=engine,
    ).first()
    return env.to_ref() if env else None


def find_project(actor, project):
    """Своя среда проекта или None; ничего не создаёт и не отмечает активность."""
    if actor.user_uuid is None:
        raise Forbidden("only the owner may read an environment")
    env = Environment.objects.filter(
        workspace__owner_id=actor.user_uuid, workspace__kind=PROJECT, workspace__scope_uuid=project
    ).first()
    return env.to_ref() if env else None


def catalog(actor, environment):
    """Таблицы текущего поколения своей среды; пусто, пока база не создана."""
    env = owned(actor, environment)
    row = EnvironmentCatalog.objects.filter(
        generation__environment=env, generation__number=env.current_generation
    ).first()
    return tuple(TableRef(name, tuple(columns)) for name, columns in row.tables.items()) if row else ()


def target(actor, environment, expected_generation):
    """Адрес поколения только для execution; поколение должно быть текущим, среда готовой."""
    env = owned(actor, environment)
    _require_usable(env, expected_generation)
    # запуск SQL отмечает активность тем же условным обновлением, которое проверяет очистка
    usable = Environment.objects.filter(pk=env.pk, status=READY, frozen_by=None, current_generation=expected_generation)
    if not usable.update(last_activity_at=Now()):
        _require_usable(owned(actor, environment), expected_generation)
        raise Conflict("environment is not ready")
    return _target(EnvironmentGeneration.objects.get(environment=env, number=expected_generation), env)


def _require_usable(env, expected_generation):
    if env.status != READY:
        raise Conflict("environment is not ready")
    if env.frozen_by is not None:
        raise Conflict("environment is frozen")
    if env.current_generation != expected_generation:
        raise VersionConflict("generation is not current")


def idle(actor):
    """(uuid, version) сред практики, которые пора очистить."""
    require_scheduler(actor)
    rows = Environment.objects.filter(
        workspace__kind=PRACTICE, status=READY, frozen_by=None, last_activity_at__lt=idle_before()
    )
    return tuple(rows.order_by("last_activity_at").values_list("uuid", "version"))


def has_open_transaction(actor, environment, expected_generation):
    """Незавершённая транзакция в любом соединении роли среды."""
    env = owned(actor, environment)
    if env.current_generation != expected_generation:
        raise VersionConflict("generation is not current")
    name = EnvironmentGeneration.objects.get(environment=env, number=expected_generation).db_name
    try:
        return for_kind(env.workspace.kind, env.engine, expected_generation).open_transaction(name)
    except (psycopg.Error, SqliteError) as err:
        raise Unavailable("cluster is not available") from err


def saved_state(actor, environment, snapshot):
    """Описывает ли снимок текущее поколение; были ли потом запуски, вызывающий узнаёт у execution."""
    require_scheduler(actor)
    snap = Snapshot.objects.filter(uuid=snapshot, environment__uuid=environment, status=SNAPSHOT_READY).first()
    if snap is None:
        return None
    gen = EnvironmentGeneration.objects.get(
        environment_id=snap.environment_id, number=F("environment__current_generation")
    )
    if gen.restored_from_id == snap.pk:
        return SavedState(gen.uuid, None, snap.size)
    if gen.number == snap.generation:
        return SavedState(gen.uuid, snap.created_at, snap.size)
    return None


def recreated(actor, environment):
    """True, если текущее поколение создано вместо очищенного."""
    env = owned(actor, environment)
    current = EnvironmentGeneration.objects.filter(environment=env, number=env.current_generation)
    return current.filter(origin=ARCHIVE).exists()


def generation_target(actor, generation):
    """Адрес любого поколения своей среды, в том числе отсечённого: нужен для сверки уже начатых запусков."""
    gen = (
        EnvironmentGeneration.objects.select_related("environment__workspace")
        .filter(uuid=generation, environment__workspace__owner_id=actor.user_uuid)
        .first()
    )
    if gen is None:
        raise NotFound("environment is not available")
    return _target(gen, gen.environment)


def _target(gen, env):
    return EnvTarget(gen.db_name, gen.number, gen.uuid, env.engine, env.engine_version, env.workspace.kind)


def snapshot_ref(actor, snapshot):
    """Готовый снимок владельца среды; чужой, неизвестный и недостроенный дают один отказ."""
    row = Snapshot.objects.filter(
        uuid=snapshot, status=SNAPSHOT_READY, environment__workspace__owner_id=actor.user_uuid
    ).first()
    if row is None or actor.user_uuid is None:
        raise NotFound("snapshot is not available")
    return row.to_ref()


def list_templates(actor):
    """Все шаблоны с результатом проверки, новые сверху; скрипт не отдаётся."""
    _require_template_reader(actor)
    rows = (
        EnvironmentTemplate.objects.select_related("check_result").defer("init_script").order_by("-created_at", "-id")
    )
    return tuple(_item(tpl) for tpl in rows)


def _item(tpl):
    check = getattr(tpl, "check_result", None)
    status, error, line = (check.status, check.error, check.line) if check else (UNCHECKED, "", None)
    return TemplateItem(tpl.uuid, tpl.title, tpl.engine, tpl.engine_version, tpl.created_at, status, error, line)


def _require_template_reader(actor):
    if not (actor.mfa_passed and (actor.has_role("content") or actor.has_role("admin"))):
        raise Forbidden("content or admin role with MFA is required")


def get_template(actor, template):
    """Движок и версия шаблона для публикации заданий; доступно ролям content и admin с MFA."""
    _require_template_reader(actor)
    tpl = EnvironmentTemplate.objects.filter(uuid=template).first()
    if tpl is None:
        raise NotFound("template not found")
    return TemplateRef(tpl.uuid, tpl.engine, tpl.engine_version)
