import hashlib
import secrets
from uuid import UUID

import psycopg
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.access import owned
from modules.environments.contracts import FAILED, KINDS, READY, RESETTING, SANDBOX, TEMPLATE, FreezeRef
from modules.environments.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    Unavailable,
    ValidationError,
    VersionConflict,
)
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Workspace
from modules.environments.provisioner import FreezeFailed, PostgresProvisioner
from modules.operations import commands as operations

PROVISION = "environments.provision"
DROP = "environments.drop"

provisioner = PostgresProvisioner()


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
    """Новое поколение из шаблона; старое отсекается сразу, а база удаляется отдельной операцией."""
    if source != TEMPLATE:
        raise ValidationError("only the template source is supported")
    env = owned(actor, environment)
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
        _new_generation(actor, env, expected_generation + 1)
        operations.begin(actor, DROP, f"drop:{old.uuid}", _digest(f"drop:{old.uuid}"))
        env.refresh_from_db()
    return env.to_ref()


def _new_generation(actor, env, number):
    name = f"env_{secrets.token_hex(8)}"
    gen = EnvironmentGeneration.objects.create(
        environment=env, number=number, db_name=name, db_role=name, origin=TEMPLATE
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
