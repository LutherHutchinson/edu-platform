"""Кластер проверок: физическая копия учебного, копирует сценарий deploy/check-db.sh."""

from contextlib import contextmanager
from datetime import datetime

import psycopg
from django.conf import settings

# сценарий копирования ждёт появления этой базы; в учебном кластере её нет, поэтому копия гасит запрос
REQUEST_DB = "copy_request"
# ключ advisory lock в базе postgres, тот же в deploy/check-db.sh
SWAP_LOCK = 725001


def _connect():
    cfg = settings.CHECK_DB
    return psycopg.connect(
        dbname="postgres",
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        autocommit=True,
    )


@contextmanager
def control():
    with _connect() as conn:
        yield conn


@contextmanager
def held():
    """Пока блок открыт, копия не подменяется; отдаёт время её начала, None если кластер занят подменой или молчит."""
    conn = began = None
    try:
        conn = _connect()
        if conn.execute("SELECT pg_try_advisory_lock_shared(%s)", [SWAP_LOCK]).fetchone()[0]:
            began = _started(conn)
    except psycopg.OperationalError:
        pass
    try:
        yield began
    finally:
        if conn:
            conn.close()


def request_copy():
    with control() as conn:
        # ожидающая проверка просит раз в секунду, ошибка дубля засоряла бы лог кластера
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [REQUEST_DB]).fetchone():
            return
        try:
            conn.execute(f"CREATE DATABASE {REQUEST_DB} ALLOW_CONNECTIONS false")
        except (psycopg.errors.DuplicateDatabase, psycopg.errors.UniqueViolation):
            pass


def copy_started_at():
    """Время начала копии: в неё попало всё, что было зафиксировано в учебном кластере раньше."""
    with control() as conn:
        return _started(conn)


def _started(conn):
    row = conn.execute(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = 'postgres'"
    ).fetchone()
    return datetime.fromisoformat(row[0])
