"""Пробная сборка базы из шаблона: под ролью среды в учебном кластере, база сразу удаляется."""

import hashlib
import math
from threading import Event, Timer

import psycopg
from django.conf import settings
from django.db.models.functions import Now

from modules.environments.contracts import CHECK_FAILED, CHECK_PASSED, CHECK_QUEUED, ERROR_LIMIT, PRACTICE
from modules.environments.models import TemplateCheck
from modules.environments.provisioner import for_kind
from modules.environments.provisioning import MAX_ATTEMPTS
from modules.environments.sqlite_provisioner import SqliteScriptError
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed

UNAVAILABLE = "Проверка не выполнилась: учебный кластер не ответил. Запустите ещё раз"
# скрипт может снять statement_timeout своей сессии, поэтому общий лимит держим снаружи
TRIAL_LIMIT = 60
TOO_LONG = "скрипт выполнялся дольше отведённого времени и остановлен"
COPY_UNSUPPORTED = "COPY из stdin и в stdout не поддерживается, используйте INSERT"
# эти SQLSTATE говорят о кластере, а не о скрипте автора
CLUSTER_STATES = ("08", "57P", "58", "XX", "53100", "53200", "53300")


def run(ref, attempt=1, beat=None):
    row, number = _row(ref.key)
    if row.run != number or row.status != CHECK_QUEUED:
        return "stale"
    if attempt > MAX_DELIVERIES:
        _finish(row, CHECK_FAILED, UNAVAILABLE)
        raise HandlerFailed("check_failed")
    expired = Event()
    try:
        cluster = for_kind(PRACTICE, row.template.engine, 1)
        size = _trial(cluster, _db_name(row.template), row.template.init_script, expired)
    except Exception as err:
        fault = _script_fault(err, row.template.init_script, expired)
        if fault:
            _finish(row, CHECK_FAILED, *fault)
            return CHECK_FAILED
        if attempt >= MAX_ATTEMPTS:
            _finish(row, CHECK_FAILED, UNAVAILABLE)
            raise HandlerFailed("check_failed") from err
        raise
    if size > (quota := settings.LEARNING_DB_QUOTA):
        _finish(row, CHECK_FAILED, f"база после скрипта занимает {_mb(size)} МБ, квота {_mb(quota)} МБ")
        return CHECK_FAILED
    _finish(row, CHECK_PASSED)
    return CHECK_PASSED


def reconcile(ref):
    row, number = _row(ref.key)
    if row.run != number or row.status != CHECK_QUEUED:
        return Outcome(DONE, row.status)
    return Outcome(NOT_DONE)


def _trial(cluster, name, script, expired):
    def stop():
        expired.set()
        cluster.terminate(name)

    watchdog = Timer(TRIAL_LIMIT, stop)
    watchdog.daemon = True
    watchdog.start()
    try:
        cluster.create(name, script)
        return cluster.size(name)
    finally:
        watchdog.cancel()
        cluster.drop(name)


def _mb(size):
    return math.ceil(size / 1024 / 1024)


def _script_fault(err, script, expired):
    """(сообщение, строка), если виноват скрипт; None при сбое кластера."""
    if isinstance(err, SqliteScriptError):
        return (err.message or "ошибка SQL"), None
    if not (isinstance(err, psycopg.Error) and getattr(err, "from_script", False)):
        return None
    if expired.is_set():
        return TOO_LONG, None
    if err.sqlstate is None:
        # без SQLSTATE psycopg отказывается от COPY сам, обрыв связи это OperationalError
        return (COPY_UNSUPPORTED, None) if isinstance(err, psycopg.ProgrammingError) else None
    if err.sqlstate.startswith(CLUSTER_STATES):
        return None
    return err.diag.message_primary or "ошибка SQL", _line(err, script)


def _line(err, script):
    position = err.diag.statement_position
    return script.count("\n", 0, int(position) - 1) + 1 if position else None


def _finish(row, status, error="", line=None):
    # номер запуска в условии: опоздавшая попытка не перетрёт новую проверку
    TemplateCheck.objects.filter(pk=row.pk, run=row.run, status=CHECK_QUEUED).update(
        status=status, error=error[:ERROR_LIMIT], line=line, updated_at=Now()
    )


def _db_name(template):
    # имя выводится из шаблона: повторная попытка находит и сносит брошенную базу
    return "env_" + hashlib.sha256(f"template-check:{template.uuid}".encode()).hexdigest()[:16]


def _row(key):
    _, template, number = key.split(":")
    return TemplateCheck.objects.select_related("template").get(template__uuid=template), int(number)
