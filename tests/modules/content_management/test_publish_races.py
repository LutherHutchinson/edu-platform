import pytest
from concurrency import together
from content_support import author, engines, make_course, package

from modules.content_management import commands
from modules.content_management.models import ContentRelease
from modules.knowledge.models import Lecture

pytestmark = pytest.mark.usefixtures("committed")


@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_sends_of_one_package_give_one_release(round_):
    course, who, data = make_course(), author(), package()

    refs = together(lambda: commands.publish_package(who, course.uuid, data, engines()).uuid, 2)

    assert refs[0] == refs[1]
    assert ContentRelease.objects.count() == 1
    assert Lecture.objects.get().current_version == 1
