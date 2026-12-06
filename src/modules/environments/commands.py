import hashlib
import secrets

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Now

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.access import owned
from modules.environments.contracts import FAILED, KINDS, READY, RESETTING, SANDBOX, TEMPLATE
from modules.environments.exceptions import Conflict, Forbidden, NotFound, ValidationError, VersionConflict
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Workspace
from modules.operations import commands as operations

PROVISION = "environments.provision"
DROP = "environments.drop"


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
            pk=env.pk, current_generation=expected_generation, status__in=(READY, FAILED)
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
    current = Environment.objects.values_list("current_generation", flat=True).get(pk=pk)
    if current != expected:
        return VersionConflict("generation is not current")
    return Conflict("environment is busy")


def _check_scope(kind, scope):
    if kind not in KINDS or (kind == SANDBOX) != (scope is None):
        raise ValidationError("kind or scope is invalid")
