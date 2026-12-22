import logging
import secrets
from contextlib import contextmanager, suppress
from datetime import timedelta
from uuid import uuid4

import psycopg
from django.conf import settings
from django.db import DatabaseError, connections, transaction
from django.db.models.functions import Now
from django.utils import timezone

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.checksums import ChecksumTimeout
from modules.environments.contracts import ABANDONED, PREPARING, PROJECT, SNAPSHOT_FAILED, SNAPSHOT_READY
from modules.environments.copying import CopyRefused
from modules.environments.exceptions import Busy, Conflict, Unavailable, ValidationError
from modules.environments.models import Environment, EnvironmentGeneration, Snapshot
from modules.environments.provisioner import for_kind, provisioner  # noqa: F401 тесты подменяют методы через модуль
from modules.environments.sqlite_provisioner import SqliteError, SqliteTooLarge
from shared.actor import ActorContext

log = logging.getLogger(__name__)


class NotFrozen(Conflict):
    pass


def take_snapshot(actor, env, token):
    """Сам снимок без проверки владельца: им пользуются команда и обработчик операции."""
    with _copy_lock(env):
        with transaction.atomic():
            row = Environment.objects.select_for_update().get(pk=env.pk)
            if row.frozen_by != token:
                raise NotFrozen("environment is not frozen by this token")
            done = Snapshot.objects.filter(environment=env, token=token).exclude(
                status__in=(SNAPSHOT_FAILED, ABANDONED)
            )
            if done := done.first():
                if done.status == SNAPSHOT_READY:
                    return done.to_ref()
                _abandon_stale(done)
            gen = EnvironmentGeneration.objects.get(environment=env, number=row.current_generation)
            snap = Snapshot.objects.create(
                environment=env, generation=gen.number, db_name=f"snap_{secrets.token_hex(8)}", token=token
            )
        return _take(actor, env, gen, snap)


def _copy_lock(env):
    return held(f"environment-snapshot:{env.uuid}")


@contextmanager
def held(key):
    # Сессионный lock переживает коммиты и освобождается, если процесс погиб
    conn = connections["default"].copy()
    # Lock живёт всё копирование, поэтому не держим соединение из пула приложения
    conn.settings_dict["OPTIONS"].pop("pool", None)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", [key])
            if not cur.fetchone()[0]:
                raise Busy("snapshot is being prepared")
            try:
                yield
            finally:
                with suppress(DatabaseError):
                    cur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [key])
    finally:
        conn.close()


def _take(actor, env, gen, snap):
    try:
        size = _cluster(env, gen.number).take(gen.db_name, snap.db_name)
        _publish(actor, env, gen, snap, size, _checksum(env, snap))
    except Exception as err:
        _fail(actor, env, snap, err)
        if isinstance(err, (CopyRefused, SqliteTooLarge)):
            raise ValidationError("database does not fit a snapshot") from err
        raise Unavailable("snapshot is not created") from err
    snap.refresh_from_db()
    return snap.to_ref()


def _checksum(env, snap):
    if env.workspace.kind != PROJECT:
        return None
    try:
        return _cluster(env, snap.generation).checksum(snap.db_name)
    except (ChecksumTimeout, psycopg.Error) as err:
        # точка полезна и без суммы: перед восстановлением проверится только наличие базы
        log.warning("snapshot has no checksum: snapshot=%s reason=%s", snap.uuid, type(err).__name__)
        return None


def _publish(actor, env, gen, snap, size, checksum):
    with transaction.atomic():
        # готовым становится только недостроенный: уборка могла успеть пометить строку брошенной
        moved = Snapshot.objects.filter(pk=snap.pk, status=PREPARING).update(
            status=SNAPSHOT_READY, size=size, checksum=checksum, updated_at=Now()
        )
        if not moved:
            raise Unavailable("snapshot was abandoned")
        audit.record(
            actor,
            "environment.snapshot_created",
            ObjectRef(ENVIRONMENT, env.uuid),
            "snapshot",
            {"generation": gen.number, "size": size},
        )


def _fail(actor, env, snap, err):
    log.warning("snapshot failed: snapshot=%s reason=%s", snap.uuid, type(err).__name__)
    # остаток базы убирает и cleanup, поэтому сбой уборки здесь не заслоняет причину отказа
    try:
        _cluster(env, snap.generation).drop(snap.db_name)
    except Exception:
        log.exception("failed to drop copy: snapshot=%s", snap.uuid)
    with transaction.atomic():
        Snapshot.objects.filter(pk=snap.pk, status=PREPARING).update(status=SNAPSHOT_FAILED, updated_at=Now())
        audit.record(
            actor,
            "environment.snapshot_failed",
            ObjectRef(ENVIRONMENT, env.uuid),
            "snapshot",
            {"generation": snap.generation, "reason": type(err).__name__},
        )


def release(env, token, unless=None):
    """Возвращает вход в базу и снимает заморозку, если она выдана под этим токеном; True, если сняла.

    Проверка и действие идут под блокировкой строки: запоздавший вызов не заденет более новую заморозку.
    """
    failure = None
    with transaction.atomic():
        row = Environment.objects.select_for_update().get(pk=env.pk)
        if row.frozen_by != token or (unless and unless()):
            return False
        name = EnvironmentGeneration.objects.get(environment=env, number=row.current_generation).db_name
        cluster = _cluster(row, row.current_generation)
        with _copy_lock(row):
            try:
                _drop_unfinished_copies(row, token, name, cluster)
                cluster.unfreeze(name)
            except (psycopg.Error, SqliteError, Busy, Unavailable) as err:
                # сбой фиксируется после коммита: уже убранные копии и их аудит не откатываются
                failure = err
            else:
                Environment.objects.filter(pk=env.pk).update(frozen_by=None, frozen_at=None, updated_at=Now())
    if failure is not None:
        if isinstance(failure, (Busy, Unavailable)):
            raise failure
        raise Unavailable("unfreeze is not confirmed") from failure
    return True


def _cluster(env, number):
    return for_kind(env.workspace.kind, env.engine, number)


def _drop_unfinished_copies(env, token, name, cluster):
    unfinished = list(Snapshot.objects.filter(environment=env, token=token, status=PREPARING))
    if unfinished and not cluster.has_source_access(name):
        for snap in unfinished:
            _abandon_stale(snap)


def _abandon_stale(snap):
    """Копию, чьи шаги ещё могут идти на сервере, не трогаем: у них свои таймауты, после них она станет брошенной."""
    if not _settled(snap):
        raise Busy("snapshot copy is still running")
    try:
        _abandon_locked(snap)
    except (psycopg.Error, SqliteError) as err:
        raise Unavailable("snapshot copy is not removed") from err


def _settled(snap):
    limits = settings.SNAPSHOTS
    wait = limits["queue_s"] + limits["transfer_s"] + limits["copy_s"] + 2 * limits["checksum_s"]
    return snap.updated_at < timezone.now() - timedelta(seconds=wait)


def abandon_unfinished(env, token):
    """Недостроенная копия прежней попытки той же заморозки: база сносится, строка помечается брошенной."""
    for snap in Snapshot.objects.filter(environment=env, token=token, status=PREPARING):
        abandon(snap)


def abandon(snap):
    with _copy_lock(snap.environment):
        _abandon_locked(snap)


def _abandon_locked(snap):
    if not Snapshot.objects.filter(pk=snap.pk, status=PREPARING).exists():
        return
    _cluster(snap.environment, snap.generation).drop(snap.db_name)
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
