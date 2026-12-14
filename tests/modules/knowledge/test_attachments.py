"""Вложения версий лекции (WORK-M1A-029, срез 2)."""

from uuid import uuid4

import pytest
from knowledge_support import content, new_lecture
from storage_support import files_setting, new_file

from modules.audit.models import AuditEvent
from modules.knowledge import queries
from modules.knowledge.exceptions import NotFound, ValidationError
from modules.knowledge.models import LectureVersion

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def root(settings, tmp_path):
    files_setting(settings, tmp_path)
    return tmp_path


def author():
    return content()


def lecture(who, files, course=None, **kw):
    return new_lecture(who, course, "intro", attachments=files, **kw)


def test_a_version_keeps_its_files_in_order():
    who, course = author(), uuid4()
    first, second = new_file(who, "a.pdf"), new_file(who, "b.pdf")

    ref = lecture(who, [str(second.uuid), first.uuid], course)

    assert queries.lecture_source(who, ref.uuid).files == (second.uuid, first.uuid)
    assert queries.get_lecture(who, ref.uuid).files == (second.uuid, first.uuid)


def test_a_new_version_keeps_files_of_another_author_and_drops_the_removed_one():
    course, first, second = uuid4(), author(), author()
    kept, removed = new_file(first, "a.pdf"), new_file(first, "b.pdf")
    lecture(first, [kept.uuid, removed.uuid], course)
    added = new_file(second, "c.pdf")

    ref = lecture(second, [kept.uuid, added.uuid], course, markdown="# Новая")

    assert queries.lecture_source(second, ref.uuid).files == (kept.uuid, added.uuid)
    old = LectureVersion.objects.get(number=1)
    assert old.attachments == [str(kept.uuid), str(removed.uuid)]


# AC-012-03
@pytest.mark.parametrize("case", ["foreign", "unknown"])
def test_a_foreign_or_unknown_file_is_not_attached(case):
    who = author()
    file = new_file(author()).uuid if case == "foreign" else uuid4()

    with pytest.raises(NotFound):
        lecture(who, [file])

    assert not LectureVersion.objects.exists()


# AC-012-04
def test_a_damaged_file_is_not_attached_and_the_event_is_recorded(root):
    who = author()
    file = new_file(who)
    next(p for p in root.rglob("*") if p.is_file()).write_bytes(b"%PDF- other")

    with pytest.raises(ValidationError, match="повреждён"):
        lecture(who, [file.uuid])

    assert not LectureVersion.objects.exists()
    event = AuditEvent.objects.get(action="file.checksum_mismatch")
    assert (event.object_type, event.object_uuid) == ("file", file.uuid)


@pytest.mark.parametrize("case", ["repeated", "too_many", "not_a_list", "garbage"])
def test_a_bad_list_is_refused(case):
    who = author()
    one = new_file(who).uuid
    files = {
        "repeated": [one, str(one)],
        "too_many": [uuid4() for _ in range(11)],
        "not_a_list": str(one),
        "garbage": ["../etc"],
    }[case]

    with pytest.raises(ValidationError):
        lecture(who, files)

    assert not LectureVersion.objects.exists()
