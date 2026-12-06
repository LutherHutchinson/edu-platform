from decimal import Decimal
from uuid import uuid4

from course_support import ADMIN
from env_support import make_template
from modules.assignments import commands
from people import actor, make_user

from modules.courses import commands as courses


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
