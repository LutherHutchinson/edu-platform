from modules.courses import queries as courses
from modules.projects.exceptions import Forbidden, NotFound
from modules.projects.models import Project


def student_enrollment(actor, offering):
    """Uuid активного зачисления самого студента; без него один not_found."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    found = courses.enrollment_of(actor, actor.user_uuid, offering)
    if found is None:
        raise NotFound("project is not available")
    return found


def require_teaching(actor, offering):
    """Преподаватель этого потока; иначе forbidden для не преподавателя и not_found для чужого потока."""
    if offering not in {o.uuid for o in courses.teaching_offerings(actor)}:
        raise NotFound("offering is not available")


def in_offering(actor, offering):
    """Студент потока или его преподаватель."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    if courses.enrollment_of(actor, actor.user_uuid, offering) is not None:
        return
    require_teaching(actor, offering)


def area_project(actor, project, lock=False):
    """Проект из области преподавателя; чужой и неизвестный дают один not_found."""
    # роль проверяем до поиска: по ответу нельзя отличить настоящий проект от выдуманного
    courses.teaching_offerings(actor)
    rows = Project.objects.select_for_update() if lock else Project.objects
    row = rows.filter(uuid=project).first()
    if row is None or row.user_uuid not in courses.reviewed_students(actor, row.offering_uuid):
        raise NotFound("project is not available")
    return row
