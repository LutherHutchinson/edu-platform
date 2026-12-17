import pytest
from concurrency import together
from content_support import author, engines, make_course, package

from modules.content_management import commands
from modules.content_management.exceptions import Conflict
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


@pytest.mark.parametrize("round_", range(3))
def test_two_different_packages_with_one_number_give_one_release_and_one_conflict(round_):
    course, who = make_course(), author()
    packs = [package(release=1, text="# A\n"), package(release=1, text="# B\n")]
    turn = iter(packs)

    def send():
        data = next(turn)
        try:
            return commands.publish_package(who, course.uuid, data, engines()).uuid
        except Conflict:
            return "conflict"

    results = together(send, 2)

    assert sorted(r == "conflict" for r in results) == [False, True]
    assert ContentRelease.objects.filter(course_uuid=course.uuid).count() == 1
    assert ContentRelease.objects.get().active is True
