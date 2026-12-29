from course_support import enroll, make_offering, make_teacher
from people import actor, make_user

from modules.projects import commands


def setup():
    """Поток с двумя группами, преподаватель на весь поток и студент первой группы."""
    offering = make_offering(2)
    teacher = make_teacher(offering)
    return offering, teacher, enroll(offering, teacher)


def group_teacher(offering, group=0):
    return make_teacher(offering, offering.group_uuids[group])


def topic(teacher, offering, title="Интернет-магазин"):
    return commands.add_topic(teacher, offering.uuid, title)


def stranger():
    return actor(user=make_user().uuid)
