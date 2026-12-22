import hashlib
import logging
import secrets
from contextlib import contextmanager, suppress
from uuid import UUID

import psycopg
from django.db import connection, transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ENVIRONMENT_TEMPLATE, ObjectRef
from modules.audit.contracts import PROJECT as PROJECT_OBJECT
from modules.environments import check_cluster, snapshots
from modules.environments.access import idle_before, owned, require_scheduler
from modules.environments.checksums import ChecksumTimeout
from modules.environments.contracts import (
    ARCHIVE,
    ARCHIVED,
    CHECK,
    CHECK_FAILED,
    CHECK_QUEUED,
    ENGINE_VERSIONS,
    FAILED,
    KINDS,
    POSTGRESQL,
    PRACTICE,
    PROJECT,
    PROVISIONED_ENGINES,
    READY,
    RESETTING,
    SANDBOX,
    SANDBOX_SCRIPT,
    SANDBOX_TITLE,
    SCRIPT_LIMIT,
    SNAPSHOT,
    SNAPSHOT_READY,
    SQLITE,
    TEMPLATE,
    TITLE_LIMIT,
    FreezeRef,
    SnapshotRef,
    TemplateRef,
)
from modules.environments.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    SessionOpen,
    SnapshotDamaged,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.environments.models import (
    Environment,
    EnvironmentGeneration,
    EnvironmentTemplate,
    Snapshot,
    TemplateCheck,
    Workspace,
)
from modules.environments.provisioner import FreezeFailed, TransactionOpen, for_kind, provisioner  # noqa: F401 тесты подменяют методы через модуль
from modules.environments.sqlite_provisioner import SqliteError
from modules.operations import commands as operations

PROVISION = "environments.provision"
DROP = "environments.drop"
SNAPSHOT_OP = "environments.snapshot"
CHECK_TEMPLATE = "environments.check_template"

log = logging.getLogger(__name__)


def create_template(actor, title, engine, init_script):
    """Новый шаблон и его проверка; тот же скрипт второй раз отдаёт прежний шаблон."""
    _require_author(actor)
    title = title.strip()
    _check_template_input(title, engine, init_script)
    version = ENGINE_VERSIONS[engine]
    checksum = _digest(init_script)
    with transaction.atomic():
        _lock_template(f"{engine}:{version}:{checksum}")
        tpl = EnvironmentTemplate.objects.filter(engine=engine, engine_version=version, checksum=checksum).first()
        if tpl is None:
            tpl = EnvironmentTemplate.objects.create(
                title=title, engine=engine, engine_version=version, init_script=init_script, checksum=checksum
            )
            data = {"engine": engine, "engine_version": version, "checksum": checksum}
            ref = ObjectRef(ENVIRONMENT_TEMPLATE, tpl.uuid)
            audit.record(actor, "environment_template.created", ref, "новый шаблон", data)
            _start_check(actor, TemplateCheck.objects.create(template=tpl))
    return TemplateRef(tpl.uuid, tpl.engine, tpl.engine_version)


def check_template(actor, template):
    """Повторяет неудачную проверку; идущую и успешную не трогает."""
    _require_author(actor)
    with transaction.atomic():
        tpl = EnvironmentTemplate.objects.filter(uuid=template).first()
        if tpl is None:
            raise NotFound("template not found")
        _lock_template(str(tpl.uuid))
        row = TemplateCheck.objects.filter(template=tpl).first()
        if row is None:
            _start_check(actor, TemplateCheck.objects.create(template=tpl))
        elif row.status == CHECK_FAILED:
            row.status, row.run, row.error, row.line = CHECK_QUEUED, row.run + 1, "", None
            row.save(update_fields=["status", "run", "error", "line", "updated_at"])
            _start_check(actor, row)


def _start_check(actor, row):
    key = f"check_template:{row.template.uuid}:{row.run}"
    operations.begin(actor, CHECK_TEMPLATE, key, _digest(key))


def _lock_template(key):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"environments.template:{key}"])


def _require_author(actor):
    if not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")


def _check_template_input(title, engine, script):
    if not 0 < len(title) <= TITLE_LIMIT or not _is_text(title):
        raise ValidationError("название: от 1 до 100 символов")
    if engine not in PROVISIONED_ENGINES:
        raise ValidationError("этот движок не поддерживается")
    if not script.strip() or len(script) > SCRIPT_LIMIT or not _is_text(script):
        raise ValidationError("скрипт: непустой текст до 100 000 символов")


def _is_text(value):
    # NUL и непарные суррогаты PostgreSQL не примет
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return "\x00" not in value


def ensure(actor, owner, offering, kind, scope, template):
    """Среда владельца по ключу: первая попытка создаёт её, повтор и гонка возвращают ту же."""
    if kind in (SANDBOX, PROJECT):
        # шаблон песочницы и проекта выбирает сервер, поэтому с произвольным шаблоном их не открыть
        raise ValidationError("шаблон песочницы и проекта выбирает сервер")
    return _ensure(actor, owner, offering, kind, scope, template)


def _ensure(actor, owner, offering, kind, scope, template):
    if actor.user_uuid is None or actor.user_uuid != owner:
        raise Forbidden("only the owner may open an environment")
    _check_scope(kind, scope)
    tpl = EnvironmentTemplate.objects.filter(uuid=template).first()
    if tpl is None:
        raise NotFound("template is not available")
    if tpl.engine == SQLITE and kind == CHECK:
        raise ValidationError("проверочные копии этого движка пока не поддерживаются")
    # у песочницы ключ включает движок шаблона, у остальных видов движок задаёт сама среда
    engine = tpl.engine if kind == SANDBOX else None
    with transaction.atomic():
        ws, created = Workspace.objects.get_or_create(
            owner_id=owner, offering_uuid=offering, kind=kind, scope_uuid=scope, engine=engine
        )
        if created:
            return _create(actor, ws, tpl).to_ref()
        return resume(actor, ws.environment.uuid)


def open_sandbox(actor, offering, engine):
    """Песочница студента на выбранной СУБД; шаблон и версию выбирает сервер, а не студент."""
    if actor.user_uuid is None:
        raise Forbidden("only the owner may open an environment")
    if type(engine) is not str or engine not in PROVISIONED_ENGINES:
        raise ValidationError("этот движок не поддерживается")
    with transaction.atomic():
        tpl = _sandbox_template(engine)
        return _ensure(actor, actor.user_uuid, offering, SANDBOX, None, tpl.uuid)


def open_project_environment(actor, offering, project, engine):
    """Постоянная среда проекта; движок и версию задаёт сервер, подмена отклоняется и попадает в аудит."""
    if actor.user_uuid is None:
        raise Forbidden("only the owner may open an environment")
    if not isinstance(project, UUID):
        raise ValidationError("проект должен быть UUID")
    if type(engine) is not str or engine != POSTGRESQL:
        # запись должна пережить отказ: вызывающий не держит внешнюю транзакцию
        with transaction.atomic():
            data = {"requested": _shown(engine)}
            audit.record(
                actor, "environment.engine_substitution_refused", ObjectRef(PROJECT_OBJECT, project), "refused", data
            )
        raise ValidationError("среда проекта работает только на закреплённом PostgreSQL")
    with transaction.atomic():
        tpl = _sandbox_template(POSTGRESQL)
        return _ensure(actor, actor.user_uuid, offering, PROJECT, project, tpl.uuid)


def _shown(engine):
    """Что попадёт в аудит из запроса студента: короткая печатная строка или имя типа."""
    if type(engine) is not str:
        return type(engine).__name__
    return engine[:32] if _is_text(engine) and engine.isprintable() else "<invalid>"


def _sandbox_template(engine):
    """Пустой шаблон закреплённой версии: один на движок, ищется по контрольной сумме, как у авторских."""
    version = ENGINE_VERSIONS[engine]
    checksum = _digest(SANDBOX_SCRIPT)
    _lock_template(f"{engine}:{version}:{checksum}")
    found = EnvironmentTemplate.objects.filter(engine=engine, engine_version=version, checksum=checksum).first()
    if found:
        return found
    return EnvironmentTemplate.objects.create(
        engine=engine, engine_version=version, init_script=SANDBOX_SCRIPT, checksum=checksum, title=SANDBOX_TITLE
    )


def _create(actor, ws, tpl):
    env = Environment.objects.create(
        workspace=ws,
        template=tpl,
        profile=ws.kind,
        engine=tpl.engine,
        engine_version=tpl.engine_version,
        last_activity_at=Now(),
    )
    audit.record(actor, "environment.created", ObjectRef(ENVIRONMENT, env.uuid), "first access", {"kind": ws.kind})
    _new_generation(actor, env, 1)
    return env


def resume(actor, environment):
    """Отмечает активность своей среды; очищенную создаёт заново из шаблона."""
    env = owned(actor, environment)
    # проверочную копию после закрытия не открывают
    if env.workspace.owner_id != actor.user_uuid or env.workspace.kind == CHECK:
        raise NotFound("environment is not available")
    with transaction.atomic():
        restored = Environment.objects.filter(pk=env.pk, status=ARCHIVED).update(
            current_generation=F("current_generation") + 1,
            status=RESETTING,
            version=F("version") + 1,
            updated_at=Now(),
            last_activity_at=Now(),
        )
        if not restored:
            Environment.objects.filter(pk=env.pk).update(last_activity_at=Now())
        env.refresh_from_db()
        if restored:
            data = {"generation": env.current_generation}
            audit.record(actor, "environment.restored", ObjectRef(ENVIRONMENT, env.uuid), "opened again", data)
            _new_generation(actor, env, env.current_generation, env.archived_from, origin=ARCHIVE)
    return env.to_ref()


def archive_idle(actor, environment, expected_version, snapshot=None):
    """Удаляет базу среды практики без активности; что можно удалять, решает вызывающий."""
    require_scheduler(actor)
    env = Environment.objects.select_related("workspace").filter(uuid=environment).first()
    if env is None or env.workspace.kind != PRACTICE:
        raise NotFound("environment is not available")
    source = None
    if snapshot is not None:
        source = Snapshot.objects.filter(uuid=snapshot, environment=env, status=SNAPSHOT_READY).first()
        if source is None:
            raise NotFound("snapshot is not available")
    with transaction.atomic():
        # одним обновлением: запуск SQL и открытие страницы меняют ту же строку, побеждает кто-то один
        moved = Environment.objects.filter(
            pk=env.pk, version=expected_version, status=READY, frozen_by=None, last_activity_at__lt=idle_before()
        ).update(status=ARCHIVED, archived_from=source, version=F("version") + 1, updated_at=Now())
        env.refresh_from_db()
        if not moved:
            if env.version != expected_version:
                raise VersionConflict("environment was changed")
            raise Conflict("environment is in use")
        gen = EnvironmentGeneration.objects.get(environment=env, number=env.current_generation)
        data = {"generation": gen.number}
        audit.record(actor, "environment.archived", ObjectRef(ENVIRONMENT, env.uuid), "idle", data)
        operations.begin(actor, DROP, f"drop:{gen.uuid}", _digest(f"drop:{gen.uuid}"))
    return env.to_ref()


def reset(actor, environment, expected_generation, source):
    """Новое поколение из шаблона или снимка; старое отсекается сразу, а база удаляется отдельной операцией."""
    if source != TEMPLATE and not isinstance(source, SnapshotRef):
        raise ValidationError("source must be the template or a snapshot")
    env = owned(actor, environment)
    # у проекта сброс только после сбоя создания: исправная постоянная БД не стирается
    if env.workspace.kind == PROJECT and (env.status != FAILED or env.current_generation > 1):
        # после первого поколения база проекта может хранить работу студента, вернуть её можно только из точки
        raise ValidationError("среду проекта не сбрасывают, восстановите её из контрольной точки")
    snap = None if source == TEMPLATE else _own_snapshot(actor, source.uuid, env)
    if type(expected_generation) is not int:
        raise VersionConflict("generation is not current")
    allowed = (FAILED,) if env.workspace.kind == PROJECT else (READY, FAILED)
    with transaction.atomic():
        moved = Environment.objects.filter(
            pk=env.pk, current_generation=expected_generation, status__in=allowed, frozen_by=None
        ).update(
            current_generation=F("current_generation") + 1,
            status=RESETTING,
            version=F("version") + 1,
            updated_at=Now(),
        )
        if not moved:
            raise _refusal(env.pk, expected_generation)
        old = EnvironmentGeneration.objects.get(environment=env, number=expected_generation)
        audit.record(
            actor,
            "environment.reset",
            ObjectRef(ENVIRONMENT, env.uuid),
            "reset",
            {"generation": expected_generation + 1},
        )
        _new_generation(actor, env, expected_generation + 1, snap)
        operations.begin(actor, DROP, f"drop:{old.uuid}", _digest(f"drop:{old.uuid}"))
        env.refresh_from_db()
    return env.to_ref()


def restore_project(actor, environment, snapshot):
    """Новое поколение среды проекта из контрольной точки; прежнее удаляется, когда новое стало ready."""
    env = owned(actor, environment)
    if env.workspace.kind != PROJECT:
        raise ValidationError("восстановление доступно только среде проекта")
    snap = _own_snapshot(actor, snapshot, env)
    # сверка подключается к снимку и не должна совпасть с его копированием для другого восстановления
    with snapshots.held(f"environment-restore:{env.uuid}"):
        if not _restorable(env).exists():
            raise Conflict("environment is busy or frozen")
        _check_intact(actor, env, snap)
        return _switch_to(actor, env, snap)


def _restorable(env):
    return Environment.objects.filter(pk=env.pk, status__in=(READY, FAILED), frozen_by=None)


def _switch_to(actor, env, snap):
    with transaction.atomic():
        moved = _restorable(env).update(
            current_generation=F("current_generation") + 1,
            status=RESETTING,
            version=F("version") + 1,
            updated_at=Now(),
        )
        if not moved:
            raise Conflict("environment is busy or frozen")
        env.refresh_from_db()
        data = {"generation": env.current_generation, "snapshot": str(snap.uuid)}
        audit.record(actor, "environment.restored_from_snapshot", ObjectRef(ENVIRONMENT, env.uuid), "restore", data)
        # старое поколение не удаляем: при сбое сборки постоянная база проекта остаётся
        _new_generation(actor, env, env.current_generation, snap)
    return env.to_ref()


def _check_intact(actor, env, snap):
    """База снимка есть и совпадает с записанной суммой; иначе поколение не переключаем."""
    # размер не сверяем: в снимке записан размер источника, а копия после смены владельца и прав весит иначе
    cluster = for_kind(env.workspace.kind, env.engine, snap.generation)
    try:
        intact = cluster.exists(snap.db_name)
        if intact and snap.checksum:
            intact = cluster.checksum(snap.db_name) == snap.checksum
    except (psycopg.Error, ChecksumTimeout) as err:
        raise Unavailable("snapshot is not checked") from err
    if not intact:
        with transaction.atomic():
            data = {"snapshot": str(snap.uuid)}
            audit.record(actor, "environment.snapshot_damaged", ObjectRef(ENVIRONMENT, env.uuid), "restore", data)
        raise SnapshotDamaged("snapshot is damaged")


def _own_snapshot(actor, snapshot, env):
    """Готовый снимок этой же среды: чужая среда того же владельца не подменяет начальное состояние."""
    row = Snapshot.objects.filter(
        uuid=snapshot, status=SNAPSHOT_READY, environment=env, environment__workspace__owner_id=actor.user_uuid
    ).first()
    if row is None or actor.user_uuid is None:
        raise NotFound("snapshot is not available")
    return row


def _new_generation(actor, env, number, snap=None, origin=TEMPLATE):
    name = f"env_{secrets.token_hex(8)}"
    gen = EnvironmentGeneration.objects.create(
        environment=env,
        number=number,
        db_name=name,
        db_role=name,
        origin=SNAPSHOT if snap else origin,
        restored_from=snap,
    )
    # провижининг идёт операцией: повтор безопасен, сверка находит готовую базу
    operations.begin(actor, PROVISION, f"provision:{gen.uuid}", _digest(f"{gen.uuid}:{env.template.checksum}"))


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _refusal(pk, expected):
    current, frozen = Environment.objects.values_list("current_generation", "frozen_by").get(pk=pk)
    if current != expected:
        return VersionConflict("generation is not current")
    if frozen is not None:
        return Conflict("environment is frozen")
    return Conflict("environment is busy")


def _check_scope(kind, scope):
    if kind not in KINDS or (kind == SANDBOX) != (scope is None):
        raise ValidationError("kind or scope is invalid")


def freeze(actor, environment, expected_generation, token):
    """Запрет входа на время снимка; токен задаёт вызывающий, поэтому повтор после сбоя доводит то же дело."""
    env = owned(actor, environment)
    _check_freeze(expected_generation, token)
    with transaction.atomic():
        row = Environment.objects.select_for_update().get(pk=env.pk)
        if row.status != READY:
            raise Conflict("environment is not ready")
        if row.current_generation != expected_generation:
            raise VersionConflict("generation is not current")
        if row.frozen_by not in (None, token):
            raise Conflict("environment is frozen by another operation")
        # повтор тем же токеном заново отсчитывает срок, иначе recover разморозит базу прямо перед снимком
        Environment.objects.filter(pk=row.pk).update(frozen_by=token, frozen_at=Now(), updated_at=Now())
        if row.frozen_by is None:
            audit.record(
                actor,
                "environment.frozen",
                ObjectRef(ENVIRONMENT, env.uuid),
                "freeze",
                {"generation": expected_generation},
            )
    name = EnvironmentGeneration.objects.get(environment=env, number=expected_generation).db_name
    try:
        for_kind(env.workspace.kind, env.engine, expected_generation).freeze(name)
    except TransactionOpen as err:
        raise SessionOpen("finish the transaction first") from err
    except (FreezeFailed, SqliteError, psycopg.Error) as err:
        raise Unavailable("freeze is not confirmed") from err
    return FreezeRef(token, expected_generation)


def unfreeze(actor, environment, token):
    """Снимает только свою заморозку; чужой токен и повтор ничего не меняют."""
    env = owned(actor, environment)
    _check_token(token)
    snapshots.release(env, token)


def _check_freeze(expected_generation, token):
    _check_token(token)
    if type(expected_generation) is not int or expected_generation < 1:
        raise ValidationError("generation must be a positive integer")


def _check_token(token):
    if not isinstance(token, UUID):
        raise ValidationError("token must be a UUID")


def snapshot(actor, environment, token):
    """Снимок замороженной среды под токеном вызывающего; готов целиком или не создан."""
    env = owned(actor, environment)
    _check_token(token)
    return snapshots.take_snapshot(actor, env, token)


def begin_snapshot(actor, environment, token):
    """Ставит снимок операцией с тремя доставками; результат операции: uuid снимка."""
    env = owned(actor, environment)
    _check_token(token)
    if Environment.objects.get(pk=env.pk).frozen_by != token:
        raise Conflict("environment is not frozen by this token")
    key = f"snapshot:{env.uuid}:{token}"
    return operations.begin(actor, SNAPSHOT_OP, key, _digest(key))


@contextmanager
def check_copy(actor, snapshot):
    """Пока блок открыт, копия кластера проверок не подменяется; True, если снимок в ней целиком.
    Иначе просит новую копию, и вызывающий повторяет после паузы."""
    snap = _checkable(actor, snapshot)
    if snap.environment.engine == SQLITE:
        yield True
        return
    with check_cluster.held() as began:
        # updated_at ставится после всех передач прав: копия, начатая раньше, могла взять половину снимка
        ready = bool(began and began > snap.updated_at)
        if not ready:
            with suppress(psycopg.OperationalError):
                check_cluster.request_copy()
        yield ready


def create_check_copy(actor, snapshot, run):
    """Временная среда kind check из готового снимка; владелец снимка или преподаватель с MFA."""
    snap = _checkable(actor, snapshot)
    if not isinstance(run, UUID):
        raise ValidationError("run must be a UUID")
    src = snap.environment
    with transaction.atomic():
        ws, created = Workspace.objects.get_or_create(
            owner_id=actor.user_uuid, offering_uuid=src.workspace.offering_uuid, kind=CHECK, scope_uuid=run
        )
        if created:
            env = Environment.objects.create(
                workspace=ws, template=src.template, profile=CHECK, engine=src.engine, engine_version=src.engine_version
            )
            audit.record(actor, "environment.created", ObjectRef(ENVIRONMENT, env.uuid), "check copy", {"kind": CHECK})
            _new_generation(actor, env, 1, snap)
        else:
            env = ws.environment
            if EnvironmentGeneration.objects.get(environment=env, number=1).restored_from_id != snap.pk:
                raise Conflict("run is already used with another snapshot")
    return env.to_ref()


def _checkable(actor, snapshot):
    snap = (
        Snapshot.objects.select_related("environment__workspace", "environment__template")
        .filter(uuid=snapshot, status=SNAPSHOT_READY)
        .first()
    )
    if snap is None or not _may_check(actor, snap):
        raise NotFound("snapshot is not available")
    return snap


def _may_check(actor, snap):
    if actor.user_uuid is None:
        return False
    return snap.environment.workspace.owner_id == actor.user_uuid or (actor.has_role("teacher") and actor.mfa_passed)


def drop_check_copy(actor, environment):
    """Закрытие проверочной копии службой: среда archived, база удаляется операцией; повтор безопасен."""
    if not actor.has_role("service"):
        raise NotFound("environment is not available")
    env = owned(actor, environment)
    if env.workspace.kind != CHECK:
        raise NotFound("environment is not available")
    with transaction.atomic():
        row = Environment.objects.select_for_update().get(pk=env.pk)
        if row.status != ARCHIVED:
            Environment.objects.filter(pk=row.pk).update(status=ARCHIVED, version=F("version") + 1, updated_at=Now())
            audit.record(actor, "environment.check_copy_dropped", ObjectRef(ENVIRONMENT, env.uuid), "check copy", {})
        gen = EnvironmentGeneration.objects.get(environment=env, number=row.current_generation)
        key = f"drop:{gen.uuid}"
        operations.begin(actor, DROP, key, _digest(key))
    return Environment.objects.select_related("workspace").get(pk=env.pk).to_ref()
