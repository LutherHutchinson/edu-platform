import hashlib
import secrets

from django.db import transaction

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.contracts import KINDS, SANDBOX, TEMPLATE
from modules.environments.exceptions import Forbidden, NotFound, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, EnvironmentTemplate, Workspace
from modules.operations import commands as operations

PROVISION = "environments.provision"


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
    name = f"env_{secrets.token_hex(8)}"
    EnvironmentGeneration.objects.create(environment=env, number=1, db_name=name, db_role=name, origin=TEMPLATE)
    audit.record(actor, "environment.created", ObjectRef(ENVIRONMENT, env.uuid), "first access", {"kind": ws.kind})
    # провижининг идёт операцией: повтор безопасен, сверка находит готовую базу
    digest = hashlib.sha256(f"{name}:{tpl.checksum}".encode()).hexdigest()
    operations.begin(actor, PROVISION, f"{ws.uuid}:1", digest)
    return env


def _check_scope(kind, scope):
    if kind not in KINDS or (kind == SANDBOX) != (scope is None):
        raise ValidationError("kind or scope is invalid")
