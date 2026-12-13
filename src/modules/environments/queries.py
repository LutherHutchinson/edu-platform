from modules.environments.access import owned
from modules.environments.contracts import (
    READY,
    SNAPSHOT_READY,
    UNCHECKED,
    EnvTarget,
    TableRef,
    TemplateItem,
    TemplateRef,
)
from modules.environments.exceptions import Conflict, Forbidden, NotFound, VersionConflict
from modules.environments.models import EnvironmentCatalog, EnvironmentGeneration, EnvironmentTemplate, Snapshot


def get(actor, environment):
    return owned(actor, environment).to_ref()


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
    if env.status != READY:
        raise Conflict("environment is not ready")
    if env.frozen_by is not None:
        raise Conflict("environment is frozen")
    if env.current_generation != expected_generation:
        raise VersionConflict("generation is not current")
    return _target(EnvironmentGeneration.objects.get(environment=env, number=expected_generation), env)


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
