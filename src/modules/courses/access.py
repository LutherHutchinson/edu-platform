from modules.courses.exceptions import Forbidden, NotFound, Unauthenticated
from modules.courses.models import CourseTeacherAssignment


def require_teacher(actor):
    if not (actor.mfa_passed and actor.has_role("teacher")):
        raise Forbidden("teacher with MFA is required")


def require_area(actor, offering, group):
    """Чужой поток скрыт, чужая группа своего потока видна, но действие запрещено."""
    groups = area(actor, offering)
    if groups is not None and group not in groups:
        raise Forbidden("group is outside the teaching area")


def area(actor, offering):
    """Группы преподавателя в потоке, None значит весь поток."""
    rows = CourseTeacherAssignment.objects.filter(offering=offering, user_id=actor.user_uuid, ended_at=None)
    groups = set(rows.values_list("group_id", flat=True))
    if not groups:
        raise NotFound("offering not found")
    return None if None in groups else groups


def require_student(actor):
    if actor.user_uuid is None:
        raise Unauthenticated("sign in to join a course")
    if actor.roles:
        raise Forbidden("only a student joins a course")
