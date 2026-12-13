"""Пробная сборка базы из шаблона: под ролью среды в учебном кластере, база сразу удаляется."""

import hashlib

import psycopg
from django.db.models.functions import Now

from modules.environments.contracts import CHECK_FAILED, CHECK_PASSED, CHECK_QUEUED, ERROR_LIMIT
from modules.environments.models import TemplateCheck
from modules.environments.provisioner import provisioner
from modules.environments.provisioning import MAX_ATTEMPTS
from modules.operations.contracts import DONE, MAX_DELIVERIES, NOT_DONE, Outcome
from modules.operations.exceptions import HandlerFailed

UNAVAILABLE = "Проверка не выполнилась: учебный кластер не ответил. Запустите ещё раз"
# эти SQLSTATE говорят о кластере, а не о скрипте автора
CLUSTER_STATES = ("08", "57P", "58", "XX", "53100", "53200", "53300")


def run(ref, attempt=1, beat=None):
    row, number = _row(ref.key)
    if row.run != number or row.status != CHECK_QUEUED:
        return "stale"
    if attempt > MAX_DELIVERIES:
        _finish(row, CHECK_FAILED, UNAVAILABLE)
        raise HandlerFailed("check_failed")
    try:
        _trial(_db_name(row.template), row.template.init_script)
    except Exception as err:
        if _scripts_fault(err):
            _finish(row, CHECK_FAILED, err.diag.message_primary or "ошибка SQL", _line(err, row.template.init_script))
            return CHECK_FAILED
        if attempt >= MAX_ATTEMPTS:
            _finish(row, CHECK_FAILED, UNAVAILABLE)
            raise HandlerFailed("check_failed") from err
        raise
    _finish(row, CHECK_PASSED)
    return CHECK_PASSED


def reconcile(ref):
    row, number = _row(ref.key)
    if row.run != number or row.status != CHECK_QUEUED:
        return Outcome(DONE, row.status)
    return Outcome(NOT_DONE)


def _trial(name, script):
    try:
        provisioner.create(name, script)
    finally:
        provisioner.drop(name)


def _scripts_fault(err):
    if not (isinstance(err, psycopg.Error) and getattr(err, "from_script", False)):
        return False
    return err.sqlstate is not None and not err.sqlstate.startswith(CLUSTER_STATES)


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
