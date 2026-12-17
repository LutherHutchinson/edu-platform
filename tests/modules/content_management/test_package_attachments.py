"""Вложения пакета (WORK-M1B-007, срез 3)."""

import hashlib
import io
import zipfile

import pytest
import yaml
from content_support import author, engines, make_course, package
from storage_support import files_setting

from modules.audit.models import AuditEvent
from modules.content_management import commands
from modules.content_management.exceptions import PackageRejected
from modules.content_management.models import ContentRelease
from modules.knowledge.models import Lecture, LectureVersion
from modules.storage.exceptions import ChecksumMismatch
from modules.storage.models import FileVersion, UploadSession

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7 slides"


@pytest.fixture(autouse=True)
def disk(settings, tmp_path):
    files_setting(settings, tmp_path)


def with_attachments(spec, lectures=None, release=1, text="# Intro\n"):
    """Пакет, в который добавлены вложения: spec это {id: (имя, содержимое)}."""
    raw = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package(release=release, text=text))) as src, zipfile.ZipFile(raw, "w") as out:
        manifest = yaml.safe_load(src.read("manifest.yaml"))
        manifest["attachments"] = [{"id": k, "name": n, "file": f"attachments/{n}"} for k, (n, _) in spec.items()]
        manifest["lectures"][0]["attachments"] = list(lectures if lectures is not None else spec)
        out.writestr("manifest.yaml", yaml.safe_dump(manifest, allow_unicode=True))
        for name in src.namelist():
            if name != "manifest.yaml":
                out.writestr(name, src.read(name))
        for _, (name, body) in spec.items():
            out.writestr(f"attachments/{name}", body)
    return raw.getvalue()


def publish(who, course, data):
    return commands.publish_package(who, course.uuid, data, engines())


def state():
    return (FileVersion.objects.count(), LectureVersion.objects.count(), ContentRelease.objects.count())


def test_a_lecture_gets_the_attached_file_of_the_author():
    who, course = author(), make_course()

    publish(who, course, with_attachments({"slides": ("slides.pdf", PDF)}))

    file = FileVersion.objects.get()
    assert file.sha256 == hashlib.sha256(PDF).hexdigest() and file.size == len(PDF)
    assert file.owner_id == who.user_uuid and file.name == "slides.pdf"
    assert LectureVersion.objects.get().attachments == [str(file.uuid)]


def test_one_file_used_by_two_lectures_is_stored_once():
    raw = io.BytesIO()
    base = with_attachments({"slides": ("slides.pdf", PDF)})
    with zipfile.ZipFile(io.BytesIO(base)) as src, zipfile.ZipFile(raw, "w") as out:
        manifest = yaml.safe_load(src.read("manifest.yaml"))
        manifest["lectures"].append(
            {"id": "second", "title": "Вторая", "file": "lectures/second.md", "attachments": ["slides"]}
        )
        out.writestr("manifest.yaml", yaml.safe_dump(manifest, allow_unicode=True))
        for name in src.namelist():
            if name != "manifest.yaml":
                out.writestr(name, src.read(name))
        out.writestr("lectures/second.md", "# Second\n")

    publish(author(), make_course(), raw.getvalue())

    assert FileVersion.objects.count() == 1
    assert {tuple(v.attachments) for v in LectureVersion.objects.all()} == {(str(FileVersion.objects.get().uuid),)}


def test_the_same_package_again_uploads_nothing():
    who, course = author(), make_course()
    data = with_attachments({"slides": ("slides.pdf", PDF)})
    publish(who, course, data)
    before = state()

    publish(who, course, data)

    assert state() == before


def test_an_invalid_package_uploads_nothing():
    data = with_attachments({"slides": ("slides.pdf", PDF)}, lectures=[])

    with pytest.raises(PackageRejected) as err:
        publish(author(), make_course(), data)

    assert "attachment_unused" in {e.code for e in err.value.report.errors}
    assert state() == (0, 0, 0) and UploadSession.objects.count() == 0


@pytest.mark.parametrize(
    "name, body",
    [("run.exe", b"MZ"), ("fake.pdf", b"not a pdf"), ("empty.pdf", b"")],
)
def test_a_file_the_storage_refuses_is_named_in_the_report(name, body):
    data = with_attachments({"slides": (name, body)})

    with pytest.raises(PackageRejected) as err:
        publish(author(), make_course(), data)

    paths = [e.path for e in err.value.report.errors]
    assert any("attachments[0]" in p for p in paths)
    assert state() == (0, 0, 0)


def test_a_failure_after_the_upload_keeps_the_old_release_and_leaves_no_attachment(monkeypatch):
    who, course = author(), make_course()
    first = publish(who, course, package(release=1))

    def boom(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr("modules.content_management.commands.assignments.publish_version", boom)

    with pytest.raises(RuntimeError):
        publish(who, course, with_attachments({"slides": ("slides.pdf", PDF)}, release=2, text="# Two\n"))

    assert LectureVersion.objects.count() == 1
    assert [r.uuid for r in ContentRelease.objects.filter(active=True)] == [first.uuid]
    assert FileVersion.objects.count() == 1
    assert not LectureVersion.objects.filter(attachments__contains=str(FileVersion.objects.get().uuid)).exists()


def test_the_release_and_the_audit_carry_ids_and_counts_not_content():
    who, course = author(), make_course()

    ref = publish(who, course, with_attachments({"slides": ("slides.pdf", PDF)}))

    row = ContentRelease.objects.get(uuid=ref.uuid)
    file = FileVersion.objects.get()
    assert {"kind": "attachment", "id": "slides", "uuid": str(file.uuid)} in row.items
    event = AuditEvent.objects.get(action="content_release.published")
    assert event.data["items"]["attachments"] == 1
    assert "slides" not in str(event.data) and "%PDF" not in str(event.data)


def test_a_new_release_with_the_same_lecture_keeps_the_old_versions_files():
    who, course = author(), make_course()
    publish(who, course, with_attachments({"slides": ("slides.pdf", PDF)}))

    publish(who, course, with_attachments({"slides": ("slides.pdf", PDF)}, release=2, text="# Two\n"))

    lecture = Lecture.objects.get()
    assert lecture.current_version == 2
    assert LectureVersion.objects.get(number=1).attachments
    assert LectureVersion.objects.get(number=2).attachments


def test_a_file_damaged_right_after_the_upload_is_named_in_the_report(monkeypatch):
    def damaged(actor, versions):
        raise ChecksumMismatch(versions[0])

    monkeypatch.setattr("modules.content_management.commands.storage_queries.attachable", damaged)

    with pytest.raises(PackageRejected) as err:
        publish(author(), make_course(), with_attachments({"slides": ("slides.pdf", PDF)}))

    assert [e.code for e in err.value.report.errors] == ["attachment_refused"]
    assert err.value.report.errors[0].path.endswith("attachments[0].file")
    assert LectureVersion.objects.count() == 0 and ContentRelease.objects.count() == 0


def test_a_refusal_on_a_later_file_leaves_the_earlier_one_unattached():
    spec = {"slides": ("slides.pdf", PDF), "bad": ("bad.pdf", b"not a pdf")}

    with pytest.raises(PackageRejected):
        publish(author(), make_course(), with_attachments(spec))

    # принятый риск среза: файлы до отказавшего уже записаны, но ни к чему не прикреплены
    assert FileVersion.objects.count() == 1
    assert LectureVersion.objects.count() == 0 and ContentRelease.objects.count() == 0
