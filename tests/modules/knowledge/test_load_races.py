from uuid import uuid4

import pytest
from concurrency import together
from knowledge_support import content, digest

from modules.knowledge import commands
from modules.knowledge.exceptions import VersionConflict
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion

pytestmark = pytest.mark.usefixtures("committed")


def load(who, course, text):
    return lambda: commands.load_lecture(who, course, "intro", text, [], digest(text)).number


# F-KNW-06
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_loads_get_two_numbers(round_):
    who, course = content(), uuid4()
    commands.load_lecture(who, course, "intro", "база", [], digest("база"))
    texts = iter(["один", "два"])

    numbers = together(lambda: load(who, course, next(texts))(), 2)

    assert sorted(numbers) == [2, 3]
    assert sorted(LectureVersion.objects.values_list("number", flat=True)) == [1, 2, 3]
    assert Lecture.objects.get().current_version == 3


# F-KNW-07
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_first_loads_make_one_lecture(round_):
    who, course = content(), uuid4()
    texts = iter(["один", "два"])

    numbers = together(lambda: load(who, course, next(texts))(), 2)

    assert sorted(numbers) == [1, 2]
    assert Lecture.objects.count() == 1
    assert Lecture.objects.get().current_version == 2


@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_first_article_loads_make_one_article(round_):
    who = content()

    def load_article():
        return commands.load_article(who, "glossary", "текст", digest("текст")).number

    numbers = together(load_article, 2)

    assert sorted(numbers) == [1, 2]
    assert ReferenceArticle.objects.count() == 1
    assert ReferenceArticleVersion.objects.count() == 2


@pytest.mark.parametrize("round_", range(3))
def test_of_two_publications_from_the_same_version_one_wins(round_):
    who, course = content(), uuid4()
    texts = iter(["один", "два"])

    def publish():
        text = next(texts)
        try:
            return commands.load_lecture(who, course, "intro", text, [], digest(text), expected_number=0).number
        except VersionConflict:
            return "conflict"

    assert sorted(together(publish, 2), key=str) == [1, "conflict"]
    assert LectureVersion.objects.count() == 1
