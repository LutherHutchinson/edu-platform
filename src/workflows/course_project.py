"""Страница курсового проекта студента: данные из projects и environments."""

from django.db import transaction

from modules.audit import commands as audit
from modules.audit.contracts import PROJECT, ObjectRef
from modules.courses import queries as courses
from modules.environments import queries as environments
from modules.environments.contracts import FAILED, PROVISIONING, READY, RESETTING
from modules.projects import queries
from shared.errors import NotFound, ValidationError

CONTEXT_TITLES = {"apk": "АПК", "digital_services": "Цифровые сервисы"}
BASE_TITLES = {READY: "Готова", PROVISIONING: "Готовится", RESETTING: "Готовится", FAILED: "Недоступна"}
SERVER_FIELDS = ("engine", "engine_version", "version", "db", "db_name", "database")


def page(actor, offering):
    ref = courses.offering_schedule(actor, offering).offering
    project = queries.my_project(actor, offering)
    if project is None:
        return {"offering": ref, "project": None}
    topics = queries.list_topics(actor, offering)
    submissions = {s.stage: s for s in queries.list_submissions(actor, project.uuid)}
    closed = {c.stage for c in queries.list_closures(actor, project.uuid)}
    env = environments.find_project(actor, project.uuid)
    return {
        "offering": ref,
        "project": project,
        "topics": topics,
        "topic_title": next((t.title for t in topics if t.uuid == project.topic), None),
        "context_title": CONTEXT_TITLES.get(project.context),
        "base": BASE_TITLES.get(env.status, "Недоступна") if env else None,
        "base_ready": bool(env) and env.status == READY and not env.frozen,
        "base_version": f"{env.engine_version}" if env else None,
        "stages": [
            {"stage": s, "submission": submissions.get(s.uuid), "closed": s.uuid in closed}
            for s in queries.list_stages(actor, offering)
        ],
        "checkpoints": queries.list_checkpoints(actor, project.uuid),
    }


def refuse_substitution(actor, project, form):
    """Движок, версию и базу задаёт сервер: их появление в форме это подмена, она отклоняется и пишется в аудит."""
    fields = [name for name in SERVER_FIELDS if name in form]
    if not fields:
        return
    if courses.enrollment_of(actor, actor.user_uuid, project.offering) is None:
        raise NotFound("project is not available")
    with transaction.atomic():
        action = "project.environment_substitution_refused"
        audit.record(actor, action, ObjectRef(PROJECT, project.uuid), "refused", {"fields": fields})
    raise ValidationError("Движок, версию и базу проекта задаёт платформа, выбрать другие нельзя.")
