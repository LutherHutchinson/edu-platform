"""Загрузка, проверки, ссылка и очистка файлов (WORK-M1A-029, срез 1)."""

import hashlib
from datetime import timedelta
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.db import ProgrammingError, connection, transaction
from django.utils import timezone
from people import actor, guest

from modules.storage import commands, queries
from modules.storage.exceptions import ChecksumMismatch, Forbidden, NotFound, ValidationError
from modules.storage.models import FileVersion, UploadSession
from shared.actor import ActorContext, Role

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7 lecture"
SERVICE = ActorContext(user_uuid=None, correlation_id=uuid4(), roles=(Role("service"),))


def author():
    return actor("content", user=uuid4())


def upload(who, name="slides.pdf", content=PDF, size=None):
    session = commands.start_upload(who, name, len(content) if size is None else size)
    return commands.complete_upload(who, session.uuid, content)


def on_disk(root):
    return [p for p in root.rglob("*") if p.is_file()]


# AC-012-01
def test_an_upload_is_hashed_and_kept(root):
    who = author()

    ref = upload(who)

    assert (ref.name, ref.content_type, ref.size) == ("slides.pdf", "application/pdf", len(PDF))
    assert ref.sha256 == hashlib.sha256(PDF).hexdigest()
    assert queries.attachable(who, [ref.uuid]) == (ref,)
    assert [p.read_bytes() for p in on_disk(root)] == [PDF]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.pdf", b"%PDF-1.4"),
        ("a.png", b"\x89PNG\r\n\x1a\n...."),
        ("a.JPG", b"\xff\xd8\xff\xe0"),
        ("a.zip", b"PK\x03\x04...."),
        ("a.docx", b"PK\x03\x04...."),
        ("запрос.sql", "SELECT 'я';".encode()),
        ("a.csv", "имя;балл".encode("cp1251")),
    ],
)
def test_allowed_types_are_accepted(name, content):
    assert upload(author(), name, content).name == name


# AC-012-06
@pytest.mark.parametrize(
    "name",
    [
        "",
        ".hidden.pdf",
        "../a.pdf",
        "a/b.pdf",
        "a\\b.pdf",
        "a\x00.pdf",
        "a\n.pdf",
        "a.exe",
        "a.svg",
        "a.html",
        "pdf",
        "я" * 200 + ".pdf",
    ],
)
def test_a_bad_name_is_refused_before_anything_is_written(root, name):
    with pytest.raises(ValidationError):
        commands.start_upload(author(), name, 10)

    assert not UploadSession.objects.exists() and not on_disk(root)


@pytest.mark.parametrize("size", [0, -1, True, "10", 20 * 1024 * 1024 + 1])
def test_a_bad_size_is_refused(size):
    with pytest.raises(ValidationError):
        commands.start_upload(author(), "a.pdf", size)


@pytest.mark.parametrize(
    ("name", "content"),
    [("a.pdf", b"MZ not a pdf"), ("a.png", PDF), ("a.zip", b"text"), ("a.txt", b"a\x00b")],
)
def test_content_that_does_not_match_the_type_is_not_written(root, name, content):
    with pytest.raises(ValidationError):
        upload(author(), name, content)

    assert not FileVersion.objects.exists() and not on_disk(root)


# AC-012-08
@pytest.mark.parametrize("sent", [PDF[:-1], PDF + b"x", b""])
def test_a_broken_upload_cannot_be_attached(root, sent):
    who = author()
    session = commands.start_upload(who, "a.pdf", len(PDF))

    with pytest.raises(ValidationError):
        commands.complete_upload(who, session.uuid, sent)

    assert not FileVersion.objects.exists() and not on_disk(root)
    assert commands.complete_upload(who, session.uuid, PDF).size == len(PDF)


def test_only_the_author_role_with_mfa_uploads():
    for who in (guest(), actor(user=uuid4()), actor("content", user=uuid4(), mfa=False), actor("teacher")):
        with pytest.raises(Forbidden):
            commands.start_upload(who, "a.pdf", 10)


# AC-012-03
def test_a_foreign_or_unknown_upload_and_version_are_not_found():
    owner, other = author(), author()
    session = commands.start_upload(owner, "a.pdf", len(PDF))
    ref = upload(owner)

    for call in (
        lambda: commands.complete_upload(other, session.uuid, PDF),
        lambda: commands.complete_upload(owner, uuid4(), PDF),
        lambda: queries.attachable(other, [ref.uuid]),
        lambda: queries.attachable(owner, [ref.uuid, uuid4()]),
        lambda: queries.get_versions(owner, [uuid4()]),
        lambda: queries.attachable(owner, ["x"]),
    ):
        with pytest.raises(NotFound):
            call()


def test_versions_are_listed_in_the_asked_order():
    who = author()
    first, second = upload(who, "a.pdf"), upload(who, "b.pdf")

    assert queries.get_versions(actor(user=uuid4()), [second.uuid, first.uuid]) == (second, first)
    assert queries.get_versions(who, []) == ()


def test_an_expired_upload_is_not_completed():
    who = author()
    session = commands.start_upload(who, "a.pdf", len(PDF))
    UploadSession.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    with pytest.raises(ValidationError):
        commands.complete_upload(who, session.uuid, PDF)


def test_a_download_returns_the_content_to_the_same_user():
    who, student = author(), actor(user=uuid4())
    ref = upload(who)

    token = queries.download_link(student, ref.uuid)

    assert queries.open_download(student, token) == (ref, PDF)
    for stranger in (who, guest()):
        with pytest.raises(NotFound):
            queries.open_download(stranger, token)


# AC-012-07
def test_an_expired_or_forged_link_is_refused(monkeypatch):
    who = author()
    token = queries.download_link(who, upload(who).uuid)

    with pytest.raises(NotFound):
        queries.open_download(who, token[:-2])
    monkeypatch.setattr(queries, "LINK_TTL", -1)
    with pytest.raises(NotFound):
        queries.open_download(who, token)


def test_a_guest_or_unknown_file_gets_no_link():
    ref = upload(author())

    with pytest.raises(Forbidden):
        queries.download_link(guest(), ref.uuid)
    with pytest.raises(NotFound):
        queries.download_link(author(), uuid4())


# AC-012-04
@pytest.mark.parametrize("damage", ["changed", "lost"])
def test_a_damaged_file_is_neither_given_nor_attached(root, damage):
    who = author()
    ref = upload(who)
    token = queries.download_link(who, ref.uuid)
    path = on_disk(root)[0]
    path.write_bytes(b"%PDF-1.7 LECTURE") if damage == "changed" else path.unlink()

    with pytest.raises(ChecksumMismatch):
        queries.open_download(who, token)
    with pytest.raises(ChecksumMismatch):
        queries.attachable(who, [ref.uuid])


# AC-012-09
def test_cleanup_removes_only_abandoned_uploads(root):
    who = author()
    kept = upload(who)
    abandoned = commands.start_upload(who, "b.pdf", len(PDF))
    fresh = commands.start_upload(who, "c.pdf", len(PDF))
    # файл мог записаться, а транзакция не дойти
    storages["files"].save(abandoned.uuid.hex, ContentFile(PDF))
    past = timezone.now() - timedelta(seconds=1)
    UploadSession.objects.exclude(uuid=fresh.uuid).update(expires_at=past)

    commands.cleanup_temporary(SERVICE)

    assert set(UploadSession.objects.values_list("uuid", flat=True)) == {
        fresh.uuid,
        UploadSession.objects.get(version__uuid=kept.uuid).uuid,
    }
    assert len(on_disk(root)) == 1 and queries.attachable(who, [kept.uuid]) == (kept,)


def test_only_the_scheduler_cleans_up():
    with pytest.raises(Forbidden):
        commands.cleanup_temporary(author())


def test_cleanup_runs_on_schedule():
    entry = settings.CELERY_BEAT_SCHEDULE["storage-cleanup"]

    assert entry["task"] == "storage.cleanup" and entry["options"]["expires"] <= entry["schedule"]


def test_the_app_role_cannot_change_a_kept_version():
    upload(author())
    for sql in (
        "UPDATE storage_fileversion SET sha256 = repeat('0', 64)",
        "DELETE FROM storage_fileversion",
        "UPDATE storage_uploadsession SET owner_id = gen_random_uuid()",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL ROLE edu_app")
                cur.execute(sql)
