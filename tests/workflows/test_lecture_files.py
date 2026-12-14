"""Ссылки на вложения лекции после проверки доступа (WORK-M1A-029, срез 2)."""

from uuid import uuid4

import pytest
from assignment_support import make_course
from course_support import enroll, interval, make_offering, make_teacher
from knowledge_support import content, new_lecture
from storage_support import files_setting, new_file

from modules.audit.models import AuditEvent
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import NotFound
from modules.storage.exceptions import ChecksumMismatch
from modules.storage.exceptions import NotFound as FileNotFound
from workflows import materials

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def root(settings, tmp_path):
    files_setting(settings, tmp_path)
    return tmp_path


def setup(open_lecture=True):
    course = make_course()
    offering = make_offering(1, course=course)
    teacher, author = make_teacher(offering), content()
    file = new_file(author)
    lecture = new_lecture(author, course.uuid, "intro", attachments=[file.uuid])
    if open_lecture:
        opens, closes = interval(start=-1, hours=2)
        target = Target("lecture", lecture.uuid)
        courses.set_availability(teacher, offering.uuid, offering.group_uuids[0], target, opens, closes, None)
    return offering, enroll(offering, teacher), lecture, file


def test_an_enrolled_student_lists_and_downloads_the_files():
    offering, student, lecture, file = setup()

    listed = materials.lecture_files(student, offering.uuid, lecture.uuid)
    token = materials.attachment_token(student, offering.uuid, lecture.uuid, file.uuid)

    assert listed == (file,)
    assert materials.download(student, token) == (file, b"%PDF-1.7 lecture")


# AC-003-04, AC-004-06
@pytest.mark.parametrize("case", ["closed", "outsider"])
def test_a_closed_or_foreign_lecture_gives_neither_the_list_nor_a_link(case):
    offering, student, lecture, file = setup(open_lecture=case != "closed")
    who = student if case == "closed" else enroll_elsewhere()

    with pytest.raises(NotFound):
        materials.lecture_files(who, offering.uuid, lecture.uuid)
    with pytest.raises(NotFound):
        materials.attachment_token(who, offering.uuid, lecture.uuid, file.uuid)


def enroll_elsewhere():
    offering = make_offering(1)
    return enroll(offering, make_teacher(offering))


# AC-012-03
def test_a_file_of_another_lecture_gets_no_link_through_an_open_one():
    offering, student, lecture, _ = setup()
    other = new_file(content())

    for file in (other.uuid, uuid4()):
        with pytest.raises((NotFound, FileNotFound)):
            materials.attachment_token(student, offering.uuid, lecture.uuid, file)


# AC-012-04
def test_a_damaged_file_is_not_given_and_the_event_is_recorded(root):
    offering, student, lecture, file = setup()
    token = materials.attachment_token(student, offering.uuid, lecture.uuid, file.uuid)
    next(p for p in root.rglob("*") if p.is_file()).write_bytes(b"%PDF- other")

    with pytest.raises(ChecksumMismatch):
        materials.download(student, token)

    event = AuditEvent.objects.get(action="file.checksum_mismatch")
    assert (event.object_uuid, event.actor_uuid) == (file.uuid, student.user_uuid)
