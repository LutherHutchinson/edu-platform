"""Страница SQL-песочницы: доступ из courses, база из environments, запуск из execution."""

from uuid import uuid4

from modules.courses import queries as courses
from modules.courses.exceptions import NotFound
from modules.environments import commands as env_commands
from modules.environments.contracts import (
    ENGINE_VERSIONS,
    POSTGRESQL,
    PROVISIONED_ENGINES,
    PROVISIONING,
    READY,
    RESETTING,
    SQLITE,
)
from modules.execution import commands as executions
from modules.execution import queries as execution_results
from shared.errors import Conflict
from workflows import practice

TITLES = {POSTGRESQL: "PostgreSQL", SQLITE: "SQLite"}


class NotReady(Conflict):
    pass


def page(actor, offering, engine):
    env = _open(actor, offering, engine)
    return {
        "offering": offering,
        "engine": engine,
        "engines": [_choice(name, engine) for name in PROVISIONED_ENGINES],
        "title": f"{TITLES[engine]} {ENGINE_VERSIONS[engine]}",
        "database": _database(env.status),
        "run_key": uuid4(),
    }


def run_sql(actor, offering, engine, sql, key):
    env = _open(actor, offering, engine)
    if env.status != READY:
        raise NotReady("the sandbox database is not ready")
    return executions.run(actor, env.uuid, env.generation, sql, None, key)


def result(actor, offering, execution):
    _enrolled(actor, offering)
    return execution_results.get(actor, execution)


def table(ref):
    return practice.table(ref)


def _open(actor, offering, engine):
    _enrolled(actor, offering)
    return env_commands.open_sandbox(actor, offering, engine)


def _enrolled(actor, offering):
    # чужой и отчисленный получают один и тот же отказ
    if courses.enrollment_of(actor, actor.user_uuid, offering) is None:
        raise NotFound("not found")


def _choice(name, current):
    return {"engine": name, "title": TITLES[name], "version": ENGINE_VERSIONS[name], "current": name == current}


def _database(status):
    if status == READY:
        return "ready"
    return "preparing" if status in (PROVISIONING, RESETTING) else "unavailable"
