from uuid import uuid4

import pytest
from assignment_support import content, make_course
from course_support import ADMIN, make_student
from people import actor, guest

from modules.courses import queries
from modules.courses.exceptions import Forbidden, NotFound

pytestmark = pytest.mark.django_db


def test_content_and_admin_read_a_course():
    course = make_course()

    for who in (content(), ADMIN):
        assert queries.get_course(who, course.uuid) == course


@pytest.mark.parametrize("who", [make_student, lambda: actor("teacher"), lambda: content(mfa=False), guest])
def test_other_roles_are_refused(who):
    with pytest.raises(Forbidden):
        queries.get_course(who(), make_course().uuid)


def test_unknown_course_is_not_found():
    with pytest.raises(NotFound):
        queries.get_course(content(), uuid4())
