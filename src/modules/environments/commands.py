import hashlib
import logging
import secrets
from uuid import UUID

import psycopg
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.access import owned
from modules.environments.contracts import (
    CHECK,
    FAILED,
    KINDS,
    PREPARING,
    READY,
    RESETTING,
    SANDBOX,
    SNAPSHOT,
    SNAPSHOT_FAILED,
    SNAPSHOT_READY,
    TEMPLATE,
    FreezeRef,
    SnapshotRef,
)
from modules.environments.copying import CopyRefused
from modules.environments.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Snapshot, Workspace
from modules.environments.provisioner import FreezeFailed, PostgresProvisioner
from modules.operations import commands as operations

PROVISION = "environments.provision"
DROP = "environments.drop"

provisioner = PostgresProvisioner()
log = logging.getLogger(__name__)


def ensure(actor, owner, offering, kind, scope, template):
    """Среда владельца по ключу: первая попытка создаёт её, повтор и гонка возвращают ту же."""
    if actor.user_uuid is None or actor.user_uuid != owner:
        raise Forbidden("only the owner may open an environment")
    _check_scope(kind, scope)
    tpl = EnvironmentTemplate.objects.filter(uuid=template).first()
    if tpl is None:
        raise NotFound("template is not available")
    with transaction.atomic():
        ws, created = Workspace.objects.get_or_create(
            owner_id=owner, offering_uuid=offering, kind=kind, scope_uuid=scope
        )
        env = _create(actor, ws, tpl) if created else ws.environment
    return env.to_ref()


def _create(actor, ws, tpl):
    env = Environment.objects.create(
        workspace=ws, template=tpl, profile=ws.kind, engine=tpl.engine, engine_version=tpl.engine_version
    )
    audit.record(actor, "environment.created", ObjectRef(ENVIRONMENT, env.uuid), "first access", {"kind": ws.kind})
    _new_generation(actor, env, 1)
    return env


def reset(actor, environment, expected_generation, source):
    """Новое поколение из шаблона или снимка; старое отсекается сразу, а база удаляется отдельной операцией."""
    if source != TEMPLATE and not isinstance(source, SnapshotRef):
        raise ValidationError("source must be the template or a snapshot")
    env = owned(actor, environment)
    snap = None if source == TEMPLATE else _own_snapshot(actor, source.uuid)
    if type(expected_generation) is not int:
        raise VersionConflict("generation is not current")
    with transaction.atomic():
        moved = Environment.objects.filter(
            pk=env.pk, current_generation=expected_generation, status__in=(READY, FAILED), frozen_by=None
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


def _own_snapshot(actor, snapshot):
    row = Snapshot.objects.filter(
        uuid=snapshot, status=SNAPSHOT_READY, environment__workspace__owner_id=actor.user_uuid
    ).first()
    if row is None or actor.user_uuid is None:
        raise NotFound("snapshot is not available")
    return row


def _new_generation(actor, env, number, snap=None):
    name = f"env_{secrets.token_hex(8)}"
    gen = EnvironmentGeneration.objects.create(
        environment=env,
        number=number,
        db_name=name,
        db_role=name,
        origin=SNAPSHOT if snap else TEMPLATE,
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
        if row.frozen_by is None:
            Environment.objects.filter(pk=row.pk).update(frozen_by=token, frozen_at=Now(), updated_at=Now())
            audit.record(
                actor,
                "environment.frozen",
                ObjectRef(ENVIRONMENT, env.uuid),
                "freeze",
                {"generation": expected_generation},
            )
    name = EnvironmentGeneration.objects.get(environment=env, number=expected_generation).db_name
    try:
        provisioner.freeze(name)
    except (FreezeFailed, psycopg.Error) as err:
        raise Unavailable("freeze is not confirmed") from err
    return FreezeRef(token, expected_generation)


def unfreeze(actor, environment, token):
    """Снимает только свою заморозку; чужой токен и повтор ничего не меняют."""
    env = owned(actor, environment)
    _check_token(token)
    if Environment.objects.get(pk=env.pk).frozen_by != token:
        return
    name = EnvironmentGeneration.objects.get(environment=env, number=env.current_generation).db_name
    try:
        provisioner.unfreeze(name)
    except psycopg.Error as err:
        raise Unavailable("unfreeze is not confirmed") from err
    Environment.objects.filter(pk=env.pk, frozen_by=token).update(frozen_by=None, frozen_at=None, updated_at=Now())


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
    with transaction.atomic():
        row = Environment.objects.select_for_update().get(pk=env.pk)
        if row.frozen_by != token:
            raise Conflict("environment is not frozen by this token")
        done = Snapshot.objects.filter(environment=env, token=token).exclude(status=SNAPSHOT_FAILED).first()
        if done:
            if done.status == SNAPSHOT_READY:
                return done.to_ref()
            raise Conflict("snapshot is being prepared")
        gen = EnvironmentGeneration.objects.get(environment=env, number=row.current_generation)
        snap = Snapshot.objects.create(
            environment=env, generation=gen.number, db_name=f"snap_{secrets.token_hex(8)}", token=token
        )
    return _take(actor, env, gen, snap)


def _take(actor, env, gen, snap):
    try:
        size = provisioner.take(gen.db_name, snap.db_name)
    except (CopyRefused, psycopg.Error) as err:
        _fail(actor, env, snap, err)
        if isinstance(err, CopyRefused):
            raise ValidationError("database does not fit a snapshot") from err
        raise Unavailable("snapshot is not created") from err
    with transaction.atomic():
        Snapshot.objects.filter(pk=snap.pk).update(status=SNAPSHOT_READY, size=size, updated_at=Now())
        audit.record(
            actor,
            "environment.snapshot_created",
            ObjectRef(ENVIRONMENT, env.uuid),
            "snapshot",
            {"generation": gen.number, "size": size},
        )
    snap.refresh_from_db()
    return snap.to_ref()


def _fail(actor, env, snap, err):
    log.warning("snapshot failed: snapshot=%s reason=%s", snap.uuid, type(err).__name__)
    with transaction.atomic():
        Snapshot.objects.filter(pk=snap.pk, status=PREPARING).update(status=SNAPSHOT_FAILED, updated_at=Now())
        audit.record(
            actor,
            "environment.snapshot_failed",
            ObjectRef(ENVIRONMENT, env.uuid),
            "snapshot",
            {"generation": snap.generation, "reason": type(err).__name__},
        )


def create_check_copy(actor, snapshot, run):
    """Временная среда kind check из готового снимка; владелец снимка или преподаватель с MFA."""
    snap = (
        Snapshot.objects.select_related("environment__workspace", "environment__template")
        .filter(uuid=snapshot, status=SNAPSHOT_READY)
        .first()
    )
    if snap is None or not _may_check(actor, snap):
        raise NotFound("snapshot is not available")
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
    return env.to_ref()


def _may_check(actor, snap):
    if actor.user_uuid is None:
        return False
    return snap.environment.workspace.owner_id == actor.user_uuid or (actor.has_role("teacher") and actor.mfa_passed)
