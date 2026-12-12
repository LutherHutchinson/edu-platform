"""Ожидание копии кластера проверок на настоящих двух кластерах."""

import os
import time
from datetime import UTC, datetime

import psycopg

from modules.environments import check_cluster

# та же переменная, что у compose: с рабочим значением 300 тесты ждали бы по пять минут
INTERVAL = int(os.environ.get("CHECK_COPY_MIN_INTERVAL", "300"))
COPY_WAIT = INTERVAL + 60


def on_check(query, params=None):
    with check_cluster.control() as conn:
        return conn.execute(query, params).fetchall()


def started():
    """None, пока кластер подменяется и не отвечает."""
    try:
        return check_cluster.copy_started_at()
    except psycopg.OperationalError:
        return None


def copy_after(moment):
    """Просит копию, начатую позже moment; запрос во время идущей копии пропадает, поэтому повторяется."""
    assert INTERVAL <= 30, "set CHECK_COPY_MIN_INTERVAL=10 for the check-db service and the tests"
    deadline = time.monotonic() + COPY_WAIT
    while time.monotonic() < deadline:
        current = started()
        if current and current > moment:
            _drop_request()
            return current
        try:
            check_cluster.request_copy()
        except psycopg.OperationalError:
            pass
        time.sleep(0.5)
    raise AssertionError(f"no copy started after {moment} within {COPY_WAIT}s")


def _drop_request():
    # лишний запрос подменил бы кластер посреди следующего теста вместе с его средами check
    with check_cluster.control() as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {check_cluster.REQUEST_DB}")


def fresh_copy():
    return copy_after(datetime.now(UTC))


def ensure_copied(db):
    """Копирует, только если базы в кластере проверок ещё нет: новая копия сносит уже созданные среды."""
    if not on_check("SELECT 1 FROM pg_database WHERE datname = %s", [db]):
        fresh_copy()
