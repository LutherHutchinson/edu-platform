"""SQL в постоянной базе курсового проекта: доступ из courses и projects, запуск из execution."""

from uuid import uuid4

from django.conf import settings
from django.db import transaction

from modules.courses import queries as courses
from modules.environments import queries as environments
from modules.environments.contracts import PROVISIONING, READY, RESETTING
from modules.execution import commands as executions
from modules.execution import queries as execution_results
from modules.projects import commands as projects
from modules.projects import queries as project_queries
from shared.errors import AppError, Conflict, NotFound


def page(actor, offering):
    env = environments.find_project(actor, _project(actor, offering).uuid)
    database = _database(env)
    session = None
    if database == "ready":
        try:
            session = execution_results.current_session(actor, env.uuid, env.generation)
        except Conflict:
            # базу заморозили или сменили между проверкой и запросом: страница всё равно открывается
            database = "busy"
    return {
        "offering": offering,
        "database": database,
        "version": env and env.engine_version,
        "generation": env and env.generation,
        "session": session,
        "session_ttl": settings.EXECUTION["session_ttl"],
        "quota_mb": settings.LEARNING_DB_QUOTA // 1024**2,
        "run_key": uuid4(),
    }


def run_sql(actor, offering, generation, sql, key, session):
    """Поколение приходит из формы: после восстановления старая вкладка получит version_conflict."""
    env = _environment(actor, _project(actor, offering))
    return executions.run(actor, env.uuid, generation, sql, session, key)


def result(actor, offering, execution):
    _project(actor, offering)
    return execution_results.get(actor, execution)


def open_session(actor, offering):
    project = _project(actor, offering)
    failure = None
    with transaction.atomic():
        # замок на проекте: вторая вкладка дождётся и получит ту же сессию
        projects.hold_project(actor, project.uuid)
        env = _environment(actor, project)
        current = execution_results.current_session(actor, env.uuid, env.generation)
        if current:
            return current
        try:
            return executions.open_session(actor, env.uuid, env.generation)
        except AppError as err:
            # отметку о потерянной сессии и аудит откатывать нельзя
            failure = err
    raise failure


def close_session(actor, offering, session):
    _project(actor, offering)
    executions.close_session(actor, session)


def _project(actor, offering):
    """Свой проект при активном зачислении; остальные получают один и тот же отказ."""
    found = project_queries.my_project(actor, offering)
    if found is None or courses.enrollment_of(actor, actor.user_uuid, offering) is None:
        raise NotFound("not found")
    return found


def _environment(actor, project):
    env = environments.find_project(actor, project.uuid)
    if env is None:
        raise Conflict("the project database is not opened")
    return env


def _database(env):
    if env is None:
        return "missing"
    if env.status == READY:
        return "busy" if env.frozen else "ready"
    return "preparing" if env.status in (PROVISIONING, RESETTING) else "unavailable"
