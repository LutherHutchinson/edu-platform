from uuid import uuid4

import pytest
from assignment_support import content
from course_support import ADMIN, make_student
from env_support import make_template
from people import actor, guest

from modules.environments import queries
from modules.environments.exceptions import Forbidden, NotFound

pytestmark = pytest.mark.django_db


def test_content_and_admin_read_a_template_without_the_script():
    tpl = make_template("CREATE TABLE secret (id int);")

    for who in (content(), ADMIN):
        ref = queries.get_template(who, tpl.uuid)
        assert (ref.uuid, ref.engine, ref.engine_version) == (tpl.uuid, "postgresql", "18")
        assert "secret" not in repr(ref)


@pytest.mark.parametrize("who", [make_student, lambda: actor("teacher"), lambda: content(mfa=False), guest])
def test_other_roles_are_refused(who):
    with pytest.raises(Forbidden):
        queries.get_template(who(), make_template().uuid)


def test_unknown_template_is_not_found():
    with pytest.raises(NotFound):
        queries.get_template(content(), uuid4())
