import logging
import secrets
from uuid import uuid4

import psycopg
from django.db import transaction
from django.db.models.functions import Now

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.contracts import ABANDONED, PREPARING, SNAPSHOT_FAILED, SNAPSHOT_READY
from modules.environments.copying import CopyRefused, CopyTimeout
from modules.environments.exceptions import Conflict, Unavailable, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import provisioner
from shared.actor import ActorContext

log = logging.getLogger(__name__)


def take_snapshot(actor, env, token):
    """Сам снимок без проверки владельца: им пользуются команда и обработчик операции."""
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
    except (CopyRefused, CopyTimeout, psycopg.Error) as err:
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


def release(env, token):
    """Возвращает вход в базу и снимает заморозку, если она выдана под этим токеном."""
    if Environment.objects.get(pk=env.pk).frozen_by != token:
        return
    name = EnvironmentGeneration.objects.get(environment=env, number=env.current_generation).db_name
    try:
        provisioner.unfreeze(name)
    except psycopg.Error as err:
        raise Unavailable("unfreeze is not confirmed") from err
    Environment.objects.filter(pk=env.pk, frozen_by=token).update(frozen_by=None, frozen_at=None, updated_at=Now())


def abandon_unfinished(env, token):
    """Недостроенная копия прежней попытки той же заморозки: база сносится, строка помечается брошенной."""
    for snap in Snapshot.objects.filter(environment=env, token=token, status=PREPARING):
        abandon(snap)


def abandon(snap):
    provisioner.drop(snap.db_name)
    with transaction.atomic():
        moved = Snapshot.objects.filter(pk=snap.pk, status=PREPARING).update(status=ABANDONED, updated_at=Now())
        if moved:
            audit.record(
                ActorContext(user_uuid=None, correlation_id=uuid4()),
                "environment.snapshot_abandoned",
                ObjectRef(ENVIRONMENT, snap.environment.uuid),
                "snapshot",
                {"generation": snap.generation},
            )
