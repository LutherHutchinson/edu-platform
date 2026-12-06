from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from course_support import ADMIN, enroll, interval, make_offering, make_teacher
from env_support import make_template
from people import actor, make_user

from modules.assignments import commands
from modules.courses import commands as courses
from modules.courses.contracts import Target


def content(mfa=True):
    return actor("content", user=make_user().uuid, mfa=mfa)


def make_course():
    return courses.create_course(ADMIN, uuid4().hex[:8], "Курс")


def new_assignment(who=None, course=None, series=None, position=None, slug=None, kind="graded"):
    course = course or make_course()
    return commands.create_assignment(who or content(), course.uuid, series, position, slug or uuid4().hex[:10], kind)


def publish(who, assignment, template=None, **kw):
    template = template or make_template()
    args = {"statement": "Условие", "max_score": Decimal("10"), "max_attempts": 3} | kw
    return commands.publish_version(
        who, assignment.uuid, args["statement"], kw.get("engine", template.engine), template.uuid,
        args["max_score"], args["max_attempts"],
    )  # fmt: skip


def open_assignment(teacher, offering, assignment, group=0, window=None):
    """Правило доступности цели assignment для группы потока."""
    opens, closes = window or interval(start=-1, hours=2)
    target = Target("assignment", assignment.uuid)
    courses.set_availability(teacher, offering.uuid, offering.group_uuids[group], target, opens, closes, None)


def attempt_setup(count=1, **publish_kw):
    """Поток, преподаватель, студент в группе 0 и опубликованное открытое задание."""
    course = make_course()
    offering = make_offering(count, course=course)
    teacher, author = make_teacher(offering), content()
    assignment = new_assignment(author, course)
    publish(author, assignment, **publish_kw)
    open_assignment(teacher, offering, assignment)
    return SimpleNamespace(
        course=course,
        offering=offering,
        teacher=teacher,
        author=author,
        assignment=assignment,
        student=enroll(offering, teacher),
    )
