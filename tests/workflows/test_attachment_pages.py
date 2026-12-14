"""Вложения на страницах лекции (WORK-M1A-029, срез 3)."""

from uuid import uuid4

import pytest
from assignment_support import content, make_course
from course_support import enroll, interval, make_offering, make_teacher
from django.core.files.uploadedfile import SimpleUploadedFile
from knowledge_support import new_lecture
from storage_support import files_setting, new_file
from web import get, post, signed_in

from modules.audit.models import AuditEvent
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.knowledge.models import Lecture, LectureVersion
from modules.storage.models import FileVersion

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7 lecture"


@pytest.fixture(autouse=True)
def root(settings, tmp_path):
    files_setting(settings, tmp_path)
    return tmp_path


@pytest.fixture
def course():
    return make_course()


@pytest.fixture
def who():
    return content()


@pytest.fixture
def author(who):
    return signed_in(who)


def new_url(course):
    return f"/materials/courses/{course.uuid}/lectures/new"


def upload(name="Слайды 1.pdf", body=PDF):
    return SimpleUploadedFile(name, body)


def form(**kw):
    return {"slug": "intro", "markdown": "# Введение", "expected_number": "0", "action": "publish"} | kw


def attached():
    lecture = Lecture.objects.get()
    version = LectureVersion.objects.get(number=lecture.current_version)
    names = {str(f.uuid): f.name for f in FileVersion.objects.all()}
    return [names[f] for f in version.attachments]


def test_publishing_attaches_the_chosen_files(author, course):
    res = post(author, new_url(course), form(files=[upload(), upload("data.csv", b"a;b")]))

    assert res.status_code == 302
    assert attached() == ["Слайды 1.pdf", "data.csv"]


def test_the_next_version_keeps_the_marked_files_and_adds_new_ones(author, who, course):
    kept, removed = new_file(who, "kept.pdf"), new_file(who, "removed.pdf")
    lecture = new_lecture(who, course.uuid, "intro", attachments=[kept.uuid, removed.uuid])
    path = f"/materials/lectures/{lecture.uuid}"

    page = get(author, path).content.decode()
    post(author, path, form(expected_number="1", keep=[str(kept.uuid)], files=[upload("new.pdf")]))

    assert f'name="keep" value="{kept.uuid}" checked' in page and "removed.pdf" in page
    assert attached() == ["kept.pdf", "new.pdf"]


def test_preview_saves_no_file_and_keeps_the_marks(author, who, course):
    one = new_file(who, "one.pdf")
    lecture = new_lecture(who, course.uuid, "intro", attachments=[one.uuid])

    res = post(
        author,
        f"/materials/lectures/{lecture.uuid}",
        form(expected_number="1", action="preview", files=[upload("new.pdf")]),
    )

    assert f'name="keep" value="{one.uuid}">' in res.content.decode()
    assert FileVersion.objects.count() == 1


# AC-012-06
def test_a_wrong_file_publishes_nothing(author, course):
    res = post(author, new_url(course), form(files=[upload("virus.exe", b"MZ")]))

    assert res.status_code == 422 and "типы: pdf" in res.content.decode()
    assert not Lecture.objects.exists() and not FileVersion.objects.exists()


def test_more_than_ten_files_are_refused_before_saving_any(author, course):
    res = post(author, new_url(course), form(files=[upload(f"{n}.pdf") for n in range(11)]))

    assert res.status_code == 422
    assert not FileVersion.objects.exists()


# AC-012-10
def test_a_form_sent_twice_gives_one_version_and_one_copy(author, course):
    first = post(author, new_url(course), form(files=[upload()]))
    second = post(author, new_url(course), form(files=[upload()]))

    assert (first.status_code, second.status_code) == (302, 302)
    assert (LectureVersion.objects.count(), FileVersion.objects.count()) == (1, 1)


def test_a_stale_form_with_other_files_is_refused_without_saving_them(author, course):
    post(author, new_url(course), form(files=[upload()]))

    res = post(author, new_url(course), form(files=[upload(body=b"%PDF-1.7 other")]))

    assert res.status_code == 409
    assert FileVersion.objects.count() == 1


# AC-012-03
def test_a_forged_mark_is_a_form_error_and_nothing_is_saved(author, course):
    res = post(author, new_url(course), form(keep=[str(uuid4())], files=[upload()]))

    assert res.status_code == 422
    assert not Lecture.objects.exists() and not FileVersion.objects.exists()


def student_stage(who, course):
    offering = make_offering(course=course)
    teacher = make_teacher(offering)
    file = new_file(who, "Слайды 1.pdf")
    lecture = new_lecture(who, course.uuid, "intro", attachments=[file.uuid])
    opens, closes = interval(start=-1)
    target = Target("lecture", lecture.uuid)
    courses.set_availability(teacher, offering.uuid, offering.group_uuids[0], target, opens, closes, None)
    page = f"/my/courses/{offering.uuid}/lectures/{lecture.uuid}"
    return signed_in(enroll(offering, teacher)), page, f"{page}/files/{file.uuid}"


def test_a_student_downloads_a_file_from_the_lecture_page(who, course):
    student, page, link = student_stage(who, course)

    html = get(student, page).content.decode()
    res = get(student, link)

    assert f'href="{link}"' in html and "Слайды 1.pdf" in html
    assert (res.status_code, res.content) == (200, PDF)
    assert res["Content-Type"] == "application/pdf"
    assert res["Content-Disposition"].startswith("attachment; filename*=utf-8''")
    assert res["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in res["Cache-Control"]


# AC-003-04
def test_a_stranger_and_a_guest_get_no_file(who, course):
    _, _, link = student_stage(who, course)
    offering = make_offering()

    assert get(signed_in(enroll(offering, make_teacher(offering))), link).status_code == 404
    assert get(signed_in(), link).status_code == 302


# AC-012-04
def test_a_damaged_file_is_not_downloaded(who, course, root):
    student, _, link = student_stage(who, course)
    next(p for p in root.rglob("*") if p.is_file()).write_bytes(b"%PDF- other")

    res = get(student, link)

    assert res.status_code == 404
    assert AuditEvent.objects.filter(action="file.checksum_mismatch").exists()
