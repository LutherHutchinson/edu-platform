"""Кластер проверок: физическая копия учебного, копирует сценарий deploy/check-db.sh."""

from contextlib import contextmanager
from datetime import datetime

import psycopg
from django.conf import settings

# сценарий копирования ждёт появления этой базы; в учебном кластере её нет, поэтому копия гасит запрос
REQUEST_DB = "copy_request"
# ключ advisory lock в базе postgres, тот же в deploy/check-db.sh
SWAP_LOCK = 725001


@contextmanager
def control():
    cfg = settings.CHECK_DB
    with psycopg.connect(
        dbname="postgres",
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        host=cfg["HOST"],
        port=cfg["PORT"],
        connect_timeout=5,
        autocommit=True,
    ) as conn:
        yield conn


def request_copy():
    with control() as conn:
        try:
            conn.execute(f"CREATE DATABASE {REQUEST_DB} ALLOW_CONNECTIONS false")
        except (psycopg.errors.DuplicateDatabase, psycopg.errors.UniqueViolation):
            pass


def copy_started_at():
    """Время начала копии: в неё попало всё, что было зафиксировано в учебном кластере раньше."""
    with control() as conn:
        row = conn.execute(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = 'postgres'"
        ).fetchone()
    return datetime.fromisoformat(row[0])
