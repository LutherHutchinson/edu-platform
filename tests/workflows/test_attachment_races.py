"""Одновременная двойная отправка формы лекции (WORK-M1A-029)."""

import pytest
from assignment_support import content, make_course
from concurrency import together
from django.core.files.uploadedfile import SimpleUploadedFile
from storage_support import files_setting

from modules.knowledge.models import LectureVersion
from modules.storage.models import FileVersion
from workflows import authoring

pytestmark = pytest.mark.usefixtures("committed")


# AC-012-10
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_publishes_give_one_version_and_one_copy(settings, tmp_path, round_):
    files_setting(settings, tmp_path)
    who, course = content(), make_course()

    def publish():
        page = authoring.lecture_form(who, course=course.uuid)
        page["form"] = {"slug": "intro", "markdown": "# Введение", "expected_number": "0"}
        page |= {"keep": [], "uploads": [SimpleUploadedFile("a.pdf", b"%PDF-1.7 x")]}
        return authoring.publish_lecture(who, page)

    first, second = together(publish, 2)

    assert first == second
    assert (LectureVersion.objects.count(), FileVersion.objects.count()) == (1, 1)
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 1
