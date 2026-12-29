"""Страницы курсовых проектов для преподавателя: список потока и карточка проекта."""

from modules.courses import queries as courses
from modules.identity import queries as identity
from modules.projects import queries
from shared.errors import NotFound
from workflows.course_project import CONTEXT_TITLES


def list_page(actor, offering):
    ref = _offering(actor, offering)
    topics = queries.list_topics(actor, offering)
    projects = queries.offering_projects(actor, offering)
    names = _names(actor, [p.user for p in projects])
    titles = {t.uuid: t.title for t in topics}
    rows = [(p, names.get(p.user, ""), titles.get(p.topic), CONTEXT_TITLES.get(p.context)) for p in projects]
    return {"offering": ref, "topics": topics, "stages": queries.list_stages(actor, offering), "rows": rows}


def require_project(actor, offering, project):
    """Проект из области преподавателя и именно этого потока; иначе один отказ."""
    _offering(actor, offering)
    found = next((p for p in queries.offering_projects(actor, offering) if p.uuid == project), None)
    if found is None:
        raise NotFound("project is not available")
    return found


def project_page(actor, offering, project):
    ref = _offering(actor, offering)
    found = require_project(actor, offering, project)
    topics = queries.list_topics(actor, offering)
    submissions = {s.stage: s for s in queries.list_submissions(actor, project)}
    closed = {c.stage for c in queries.list_closures(actor, project)}
    saved = {p.stage for p in queries.list_checkpoints(actor, project)}
    return {
        "offering": ref,
        "project": found,
        "student": _names(actor, [found.user]).get(found.user, ""),
        "topic_title": next((t.title for t in topics if t.uuid == found.topic), None),
        "context_title": CONTEXT_TITLES.get(found.context),
        "history": [
            (c, CONTEXT_TITLES.get(c.context_from), CONTEXT_TITLES.get(c.context_to))
            for c in queries.context_history(actor, project)
        ],
        "stages": [
            {"stage": s, "submission": submissions.get(s.uuid), "closed": s.uuid in closed, "saved": s.uuid in saved}
            for s in queries.list_stages(actor, offering)
        ],
    }


def _offering(actor, offering):
    found = next((o for o in courses.teaching_offerings(actor) if o.uuid == offering), None)
    if found is None:
        raise NotFound("offering is not available")
    return found


def _names(actor, users):
    return {u.uuid: u.full_name for u in identity.get_users(actor, users)} if users else {}
