import select
import threading
import time

import psycopg
from psycopg import pq


class SessionError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Full(Exception):
    pass


class Unavailable(Exception):
    pass


class Stale(Exception):
    pass


def _dead(conn):
    """Сервер мог закрыть простаивающую сессию (например по idle_in_transaction_session_timeout)."""
    pg = conn.pgconn
    try:
        # сначала приходит сообщение об ошибке, потом конец потока: читаем, пока есть что читать
        for _ in range(5):
            if not select.select([pg.socket], [], [], 0)[0]:
                break
            pg.consume_input()
    except (psycopg.Error, ValueError, OSError):
        return True
    return pg.status == pq.ConnStatus.BAD


class _Session:
    def __init__(self, sid, owner, conn):
        self.sid, self.owner, self.conn = sid, owner, conn
        self.pid = conn.info.backend_pid
        self.last_used = time.monotonic()
        self.busy = False


class Sessions:
    """Соединения режима Session живут здесь: команды одной транзакции идут в одно соединение."""

    def __init__(self, registry, cluster, ttl, limit):
        self._registry, self._cluster, self._ttl, self._limit = registry, cluster, ttl, limit
        self._open = {}
        self._lock = threading.Lock()

    def open(self, sid, owner):
        """created, exists или conflict; Full и Unavailable при отказе."""
        rec = self._registry.session_find(sid)
        if rec:
            if rec.owner != owner:
                return "conflict"
            return "exists" if rec.status == "open" else "unavailable"
        if not self._registry.admit(owner[0], owner[1]):
            raise Stale
        with self._lock:
            if len(self._open) >= self._limit:
                raise Full
        try:
            conn = self._cluster.connect(owner[0])
        except psycopg.Error as err:
            raise Unavailable from err
        session = _Session(sid, owner, conn)
        if not self._registry.session_reserve(sid, owner, session.pid):
            conn.close()
            return "exists"
        with self._lock:
            self._open[sid] = session
        return "created"

    def acquire(self, sid, owner):
        rec = self._registry.session_find(sid)
        if rec is None or rec.owner != owner:
            raise SessionError("not_found")
        with self._lock:
            session = self._open.get(sid)
            if session is None:
                raise SessionError("session_expired" if rec.status == "expired" else "session_unavailable")
            if session.busy:
                raise SessionError("session_busy")
            if not _dead(session.conn):
                session.busy = True
                return session
            del self._open[sid]
        self._shut(session, "lost", release=False)
        raise SessionError("session_unavailable")

    def release(self, session):
        session.last_used = time.monotonic()
        session.busy = False

    def close(self, sid, owner):
        """Закрывает сессию и откатывает транзакцию; для уже закрытой возвращает её итоговый статус."""
        rec = self._registry.session_find(sid)
        if rec is None or rec.owner != owner:
            raise SessionError("not_found")
        with self._lock:
            session = self._open.get(sid)
            if session is None:
                return rec.status
            if session.busy:
                raise SessionError("session_busy")
            del self._open[sid]
        self._shut(session, "closed", release=True)
        return "closed"

    def expire(self):
        now = time.monotonic()
        with self._lock:
            idle = [s for s in self._open.values() if not s.busy and now - s.last_used > self._ttl]
            for session in idle:
                del self._open[session.sid]
        for session in idle:
            self._shut(session, "expired", release=True)

    def lose(self, session):
        """Backend мог пережить соединение: pid остаётся в реестре, пока остановка не подтверждена."""
        with self._lock:
            self._open.pop(session.sid, None)
        self._shut(session, "lost", release=False)

    def _shut(self, session, status, release):
        try:
            session.conn.close()
        except psycopg.Error:
            release = False
        self._registry.session_set(session.sid, status, release)
