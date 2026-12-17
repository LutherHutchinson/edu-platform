"""Страница загрузки пакета (WORK-M1B-007, срез 4)."""

import pytest
from content_support import author, make_course, package
from django.core.files.uploadedfile import SimpleUploadedFile
from people import actor, make_user
from web import get, post, signed_in

from modules.content_management import contracts
from modules.content_management.models import ContentRelease
from modules.knowledge.models import LectureVersion

pytestmark = pytest.mark.django_db


@pytest.fixture
def course():
    return make_course()


@pytest.fixture
def client():
    return signed_in(author())


def url(course):
    return f"/materials/courses/{course.uuid}/package"


def send(client, course, data, name="pack.zip"):
    return post(client, url(course), {"package": SimpleUploadedFile(name, data, content_type="application/zip")})


def test_the_course_page_offers_the_package_page_and_the_page_shows_a_form(client, course):
    inside = get(client, f"/materials/courses/{course.uuid}").content.decode()
    page = get(client, url(course))
    text = page.content.decode()

    assert f'href="{url(course)}"' in inside
    assert page.status_code == 200
    assert 'enctype="multipart/form-data"' in text and 'type="file"' in text and 'name="package"' in text


@pytest.mark.parametrize("who", ["guest", "student", "no_mfa"])
def test_only_an_author_with_mfa_gets_in(course, who):
    clients = {
        "guest": signed_in(),
        "student": signed_in(actor(user=make_user().uuid)),
        "no_mfa": signed_in(author(mfa=False)),
    }
    client = clients[who]
    expected = 302 if who == "guest" else 403

    assert get(client, url(course)).status_code == expected
    assert send(client, course, package()).status_code == expected
    assert ContentRelease.objects.count() == 0


def test_a_valid_package_is_published_and_the_page_shows_the_release(client, course):
    done = send(client, course, package(release=3))

    assert done.status_code == 302 and done["Location"] == f"{url(course)}?published=3"
    assert ContentRelease.objects.get().number == 3 and LectureVersion.objects.count() == 1
    text = get(client, done["Location"]).content.decode()
    assert "Релиз 3 опубликован" in text and "активный релиз: 3" in text.lower()


def test_an_invalid_package_shows_every_error_with_its_place_and_creates_nothing(client, course):
    done = send(client, course, package(extra={"articles/orphan.md": "x"}))

    text = done.content.decode()
    assert done.status_code == 422
    assert "articles/orphan.md" in text and "file_unreferenced" in text
    assert ContentRelease.objects.count() == 0 and LectureVersion.objects.count() == 0


def test_a_capped_report_says_that_not_all_errors_are_shown(client, course, monkeypatch):
    monkeypatch.setattr(contracts, "MAX_ERRORS", 2)
    extra = {f"articles/o{i}.md": "x" for i in range(5)}

    text = send(client, course, package(extra=extra)).content.decode()

    assert "Показаны не все" in text


def test_a_release_number_not_above_the_last_is_a_conflict_with_a_clear_text(client, course):
    send(client, course, package(release=2))

    done = send(client, course, package(release=2, text="# Other\n"))

    assert done.status_code == 409 and "Номер релиза" in done.content.decode()
    assert ContentRelease.objects.count() == 1


def test_the_same_package_again_says_it_is_already_published(client, course):
    data = package(release=1)
    send(client, course, data)

    done = send(client, course, data)

    assert done.status_code == 302 and done["Location"] == f"{url(course)}?exists=1"
    assert "уже опубликован" in get(client, done["Location"]).content.decode()
    assert ContentRelease.objects.count() == 1 and LectureVersion.objects.count() == 1


def test_no_file_is_a_clear_refusal(client, course):
    done = post(client, url(course), {})

    assert done.status_code == 422 and "выберите файл" in done.content.decode().lower()


def test_not_a_zip_is_a_report_not_a_crash(client, course):
    done = send(client, course, b"plain text")

    assert done.status_code == 422 and "not_a_zip" in done.content.decode()


def test_a_file_over_the_archive_limit_is_reported_without_reading_it_whole(client, course, monkeypatch):
    monkeypatch.setattr(contracts, "MAX_ARCHIVE", 100)

    done = send(client, course, package())

    assert done.status_code == 422 and "archive_too_large" in done.content.decode()


def test_markup_in_an_entry_name_is_escaped(client, course):
    done = send(client, course, package(extra={"articles/<b>x</b>.md": "x"}))

    text = done.content.decode()
    assert "<b>x</b>" not in text and "&lt;b&gt;x&lt;/b&gt;" in text


def test_the_page_lists_the_releases_of_the_course_newest_first(client, course):
    send(client, course, package(release=1))
    send(client, course, package(release=2, text="# Two\n"))

    text = get(client, url(course)).content.decode()

    assert text.index("Релиз 2") < text.index("Релиз 1")


@pytest.mark.parametrize("value", ["<b>x</b>", "1 2", "999999999999", "-1", "abc"])
def test_the_result_marks_in_the_address_show_only_a_short_number(client, course, value):
    for mark in ("published", "exists"):
        text = get(client, f"{url(course)}?{mark}={value}").content.decode()

        assert 'role="status"' not in text and "<b>x</b>" not in text


def test_a_failure_of_a_neighbour_module_is_shown_on_the_page_not_as_a_missing_account(client, course, monkeypatch):
    from modules.storage.exceptions import ValidationError as StorageRefusal

    def refuse(*args, **kwargs):
        raise StorageRefusal("файл слишком большой")

    monkeypatch.setattr("workflows.packaging.publish", refuse)

    done = send(client, course, package())

    assert done.status_code == 422 and "файл слишком большой" in done.content.decode()


def test_rate_limiting_is_shown_as_a_wait_message(client, course, monkeypatch):
    from shared.errors import RateLimited

    def limited(*args, **kwargs):
        raise RateLimited("slow down")

    monkeypatch.setattr("workflows.packaging.publish", limited)

    assert send(client, course, package()).status_code == 429


def test_the_archive_is_read_with_a_hard_cap(client, course):
    seen = []

    class Spy:
        def read(self, size=-1):
            seen.append(size)
            return b"x"

    from workflows import packaging

    packaging.read(Spy())

    assert seen == [contracts.MAX_ARCHIVE + 1]


def test_an_admin_without_the_content_role_is_refused(course):
    admin = signed_in(actor("admin", user=make_user().uuid))

    assert get(admin, url(course)).status_code == 403
    assert send(admin, course, package()).status_code == 403


def test_an_unknown_course_is_not_found(client):
    from uuid import uuid4

    assert get(client, f"/materials/courses/{uuid4()}/package").status_code == 404


def test_a_message_from_another_module_is_escaped(client, course, monkeypatch):
    from modules.content_management.contracts import PackageError, PackageReport
    from modules.content_management.exceptions import PackageRejected

    def refuse(*args, **kwargs):
        error = PackageError("manifest.yaml", "owner_refused", "<script>alert(1)</script>")
        raise PackageRejected(PackageReport(False, (error,), 1, {}, "0" * 64))

    monkeypatch.setattr("workflows.packaging.publish", refuse)

    text = send(client, course, package()).content.decode()

    assert "<script>alert(1)</script>" not in text and "&lt;script&gt;" in text
