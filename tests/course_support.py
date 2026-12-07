from datetime import date, timedelta
from uuid import uuid4

from django.utils import timezone
from people import actor, make_user

from modules.academic_structure import commands as groups
from modules.courses import commands

ADMIN = actor("admin")


def make_offering(count=1, course=None, group_ids=None):
    ids = group_ids or [groups.create_group(ADMIN, uuid4().hex[:8], "Группа", 2026).uuid for _ in range(count)]
    course = course or commands.create_course(ADMIN, uuid4().hex[:8], "Курс")
    release = commands.create_release(ADMIN, course.uuid)
    return commands.create_offering(ADMIN, release.uuid, "Поток", date(2026, 9, 1), date(2027, 6, 30), ids)


def make_teacher(offering, group=None):
    user = make_user()
    commands.assign_teacher(ADMIN, offering.uuid, user.uuid, group)
    return actor("teacher", user=user.uuid)


def make_student():
    return actor(user=make_user().uuid)


def tomorrow():
    return timezone.now() + timedelta(days=1)


def make_invite(offering=None, teacher=None, max_uses=None, group=0):
    offering = offering or make_offering()
    teacher = teacher or make_teacher(offering)
    return commands.create_invite(teacher, offering.uuid, offering.group_uuids[group], tomorrow(), max_uses)


def interval(start=1, hours=24):
    opens = timezone.now() + timedelta(hours=start)
    return opens, opens + timedelta(hours=hours)


def enroll(offering, teacher, group=0):
    """Студент с подтверждённой заявкой: Enrollment и членство в группе."""
    student = make_student()
    request = commands.request_join(student, make_invite(offering, teacher, group=group).code)
    commands.approve_join(teacher, [request.uuid])
    return student
