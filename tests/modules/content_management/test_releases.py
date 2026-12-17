import pytest
from content_support import author, engines, make_course, package
from people import actor, guest

from modules.content_management import commands, queries
from modules.content_management.exceptions import Forbidden

pytestmark = pytest.mark.django_db


def test_the_releases_of_a_course_come_newest_first_with_the_active_one_marked():
    who, course = author(), make_course()
    commands.publish_package(who, course.uuid, package(release=1), engines())
    commands.publish_package(who, course.uuid, package(release=2, text="# Two\n"), engines())
    commands.publish_package(who, make_course().uuid, package(release=7), engines())

    items = queries.list_releases(who, course.uuid)

    assert [(r.number, r.active) for r in items] == [(2, True), (1, False)]


@pytest.mark.parametrize("who", [guest(), actor(), actor("teacher"), actor("content", mfa=False), actor("admin")])
def test_only_an_author_with_mfa_lists_releases(who):
    with pytest.raises(Forbidden):
        queries.list_releases(who, make_course().uuid)
