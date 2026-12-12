import logging
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from psycopg import sql

from modules.audit import commands as audit
from modules.audit.contracts import ENVIRONMENT, ObjectRef
from modules.environments.models import EnvironmentGeneration
from shared.actor import ActorContext

# меньше клиентских дедлайнов: сервер сам снимает ожидание и не копит брошенные backend
LOCK_TIMEOUT_MS = 8000
LOCK_GRACE = 1.0
CLIENT_STALL = 2.0
WATCH_INTERVAL = 0.2
WATCH_RETRY = 1.0
TERMINATE_WAIT_MS = 1000
# только роли сред: платформенные и административные сессии не обрываются
BLOCKERS = (
    "SELECT a.pid, a.usename FROM unnest(pg_blocking_pids(%s)) b"
    " JOIN pg_stat_activity a ON a.pid = b WHERE a.usename ~ '^env_'"
)
# DROP DATABASE ждёт каждый backend кластера, а застрявший на отдаче результата сам не отвечает
STALLED = (
    "SELECT a.pid, a.usename FROM pg_stat_activity w, pg_stat_activity a WHERE w.pid = %s"
    " AND w.wait_event = 'ProcSignalBarrier' AND a.wait_event = 'ClientWrite' AND a.usename ~ '^env_'"
)

log = logging.getLogger(__name__)


@contextmanager
def unblocking(prov, conn):
    """Ограничивает ожидание блокировок и обрывает студенческие сессии, из-за которых команда стоит."""
    conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT_MS)))
    done = threading.Event()
    watcher = threading.Thread(target=_watch_blockers, args=(prov, conn.info.backend_pid, done), daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def _watch_blockers(prov, waiter, done):
    if done.wait(LOCK_GRACE):
        return
    held, stalled = {}, {}
    while not done.is_set():
        try:
            with prov.control(unblock=False) as conn:
                while not done.wait(WATCH_INTERVAL):
                    _end_holders(conn, waiter, held)
                    _end_stalled(conn, waiter, stalled)
        except Exception as err:
            # на ожидание барьера lock_timeout не действует, поэтому наблюдатель не сдаётся
            log.warning("lock watcher failed: waiter=%s err=%r", waiter, err)
            done.wait(WATCH_RETRY)


def _end_holders(conn, waiter, seen):
    rows = conn.execute(BLOCKERS, [waiter]).fetchall()
    # отсчёт идёт заново для каждого нового ожидания
    for pid in seen.keys() - {pid for pid, _ in rows}:
        del seen[pid]
    for pid, role in rows:
        if time.monotonic() - seen.setdefault(pid, time.monotonic()) >= LOCK_GRACE:
            _terminate(conn, pid, role, "holds a lock")


def _end_stalled(conn, waiter, seen):
    rows = conn.execute(STALLED, [waiter]).fetchall()
    for pid in seen.keys() - {pid for pid, _ in rows}:
        del seen[pid]
    for pid, role in rows:
        if time.monotonic() - seen.setdefault(pid, time.monotonic()) >= CLIENT_STALL:
            _terminate(conn, pid, role, "client does not read")


def _terminate(conn, pid, role, reason):
    log.warning("terminating blocking session: pid=%s role=%s reason=%s", pid, role, reason)
    conn.execute("SELECT pg_terminate_backend(%s, %s)", [pid, TERMINATE_WAIT_MS])
    _audit(role, reason)


def _audit(role, reason):
    # своя транзакция в потоке наблюдателя: запись остаётся, даже если операция платформы откатится
    try:
        gen = EnvironmentGeneration.objects.select_related("environment").filter(db_name=role).first()
        if gen is None:
            return
        with transaction.atomic():
            audit.record(
                ActorContext(user_uuid=None, correlation_id=uuid4()),
                "environment.session_terminated",
                ObjectRef(ENVIRONMENT, gen.environment.uuid),
                reason,
                {"generation": gen.number},
            )
    except DatabaseError as err:
        # обрыв уже сделан, наблюдатель должен разбирать остальные блокировки
        log.error("session termination is not audited: role=%s err=%s", role, type(err).__name__)
    finally:
        connection.close()
