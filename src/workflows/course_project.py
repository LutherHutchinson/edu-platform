"""Страница курсового проекта студента: данные из projects и environments."""

from modules.courses import queries as courses
from modules.environments import queries as environments
from modules.environments.contracts import FAILED, PROVISIONING, READY, RESETTING
from modules.projects import queries

CONTEXT_TITLES = {"apk": "АПК", "digital_services": "Цифровые сервисы"}
BASE_TITLES = {READY: "Готова", PROVISIONING: "Готовится", RESETTING: "Готовится", FAILED: "Недоступна"}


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
