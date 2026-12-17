from modules.courses import queries as courses
from modules.projects import access
from modules.projects.exceptions import Forbidden, NotFound
from modules.projects.models import Project, ProjectContextChange, ProjectStage, ProjectTopic


def my_project(actor, offering):
    """Свой проект в потоке, None если ещё не открыт."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    row = Project.objects.filter(offering_uuid=offering, user_uuid=actor.user_uuid).first()
    return row.to_ref() if row else None


def list_topics(actor, offering):
    access.in_offering(actor, offering)
    return tuple(r.to_ref() for r in ProjectTopic.objects.filter(offering_uuid=offering).order_by("title", "id"))


def list_stages(actor, offering):
    access.in_offering(actor, offering)
    return tuple(r.to_ref() for r in ProjectStage.objects.filter(offering_uuid=offering).order_by("position"))


def offering_projects(actor, offering):
    """Проекты студентов из области преподавателя."""
    students = courses.reviewed_students(actor, offering)
    rows = Project.objects.filter(offering_uuid=offering, user_uuid__in=students).order_by("created_at", "id")
    return tuple(r.to_ref() for r in rows)


def context_history(actor, project):
    """История смен контекста: владелец проекта и преподаватель из области."""
    row = Project.objects.filter(uuid=project).first()
    if row is None:
        raise NotFound("project is not available")
    if row.user_uuid != actor.user_uuid:
        access.area_project(actor, project)
    changes = ProjectContextChange.objects.filter(project=row).order_by("id")
    return tuple(c.to_ref() for c in changes)
