from modules.courses import queries as courses
from modules.projects import access, checks
from modules.projects.exceptions import Forbidden
from modules.projects.models import (
    Project,
    ProjectCheckpoint,
    ProjectContextChange,
    ProjectStage,
    ProjectTopic,
    StageClosure,
    StageSubmission,
)


def my_project(actor, offering):
    """Свой проект в потоке, None если ещё не открыт."""
    checks.uuid(offering)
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
    checks.uuid(offering)
    students = courses.reviewed_students(actor, offering)
    rows = Project.objects.filter(offering_uuid=offering, user_uuid__in=students).order_by("created_at", "id")
    return tuple(r.to_ref() for r in rows)


def context_history(actor, project):
    """История смен контекста: владелец проекта и преподаватель из области."""
    checks.uuid(project)
    row = Project.objects.filter(uuid=project, user_uuid=actor.user_uuid).first() if actor.user_uuid else None
    if row is None:
        row = access.area_project(actor, project)
    changes = ProjectContextChange.objects.filter(project=row).order_by("id")
    return tuple(c.to_ref() for c in changes)


def list_checkpoints(actor, project):
    """Точки проекта, новые сверху: владелец и преподаватель из области."""
    checks.uuid(project)
    row = Project.objects.filter(uuid=project, user_uuid=actor.user_uuid).first() if actor.user_uuid else None
    if row is None:
        row = access.area_project(actor, project)
    rows = ProjectCheckpoint.objects.filter(project=row).select_related("project", "stage").order_by("-id")
    return tuple(r.to_ref() for r in rows)


def _visible_project(actor, project):
    checks.uuid(project)
    row = Project.objects.filter(uuid=project, user_uuid=actor.user_uuid).first() if actor.user_uuid else None
    return row or access.area_project(actor, project)


def list_submissions(actor, project):
    """Сдачи этапов проекта: владелец и преподаватель из области."""
    row = _visible_project(actor, project)
    rows = StageSubmission.objects.filter(project=row).select_related("project", "stage").order_by("stage__position")
    return tuple(r.to_ref() for r in rows)


def list_closures(actor, project):
    """Закрытые этапы проекта: владелец и преподаватель из области."""
    row = _visible_project(actor, project)
    rows = StageClosure.objects.filter(project=row).select_related("project", "stage").order_by("stage__position")
    return tuple(r.to_ref() for r in rows)
