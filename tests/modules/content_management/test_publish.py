"""Публикация релиза пакета одной транзакцией (WORK-M1B-007, срез 2)."""

import io
import os
import zipfile
from uuid import uuid4

import pytest
import yaml
from content_support import author, engines, make_course, package
from django.db import ProgrammingError, connection, transaction
from people import actor, guest

from modules.assignments.models import Assignment, AssignmentVersion
from modules.audit.models import AuditEvent
from modules.content_management import commands
from modules.content_management.exceptions import Conflict, Forbidden, NotFound, PackageRejected, ValidationError
from modules.content_management.models import ContentRelease
from modules.courses.models import AvailabilityRule
from modules.environments.models import EnvironmentTemplate
from modules.knowledge.models import Lecture, LectureVersion, ReferenceArticle, ReferenceArticleVersion

pytestmark = pytest.mark.django_db


def publish(who, course, data):
    return commands.publish_package(who, course.uuid, data, engines())


def counts():
    models = (
        Lecture,
        LectureVersion,
        ReferenceArticle,
        ReferenceArticleVersion,
        Assignment,
        AssignmentVersion,
        EnvironmentTemplate,
        ContentRelease,
    )
    return tuple(m.objects.count() for m in models)


def active(course):
    return list(ContentRelease.objects.filter(course_uuid=course.uuid, active=True))


def test_a_valid_package_becomes_the_active_release_with_every_element():
    course = make_course()

    ref = publish(author(), course, package(release=3))

    assert ref.number == 3 and ref.course == course.uuid
    (row,) = active(course)
    assert row.uuid == ref.uuid and row.number == 3
    assert counts() == (1, 1, 1, 1, 1, 1, 1, 1)
    assert Lecture.objects.get().current_version == 1
    assert Assignment.objects.get().slug == "select-1"
    assert Assignment.objects.get().current_version == 1


def test_the_previous_release_is_deactivated_by_the_next_one():
    course, who = make_course(), author()
    first = publish(who, course, package(release=1))

    second = publish(who, course, package(release=2, text="# Intro 2\n"))

    (row,) = active(course)
    assert row.uuid == second.uuid
    assert ContentRelease.objects.get(uuid=first.uuid).active is False


def test_a_second_release_adds_versions_to_the_same_elements():
    course, who = make_course(), author()
    publish(who, course, package(release=1))

    publish(who, course, package(release=2, text="# Intro 2\n", statement="New text.\n"))

    assert Lecture.objects.count() == 1 and Lecture.objects.get().current_version == 2
    assert LectureVersion.objects.filter(number=1).get().markdown == "# Intro\n"
    assert Assignment.objects.count() == 1 and Assignment.objects.get().current_version == 2
    assert AssignmentVersion.objects.get(number=1).statement.strip() == "Select all rows."


def test_only_one_release_may_be_active_in_the_database():
    course = make_course()
    ref = publish(author(), course, package())
    row = ContentRelease.objects.get(uuid=ref.uuid)

    with pytest.raises(Exception, match="unique|duplicate"):
        ContentRelease.objects.create(
            course_uuid=course.uuid, number=99, sha256="f" * 64, author_uuid=row.author_uuid, items=[], active=True
        )


@pytest.mark.parametrize("number", [1, 2])
def test_a_release_number_not_above_the_last_is_a_conflict(number):
    course, who = make_course(), author()
    publish(who, course, package(release=2))
    before = counts()

    with pytest.raises(Conflict):
        publish(who, course, package(release=number, text="# Other\n"))

    assert counts() == before


def test_an_invalid_package_changes_nothing_and_names_the_place():
    course, who = make_course(), author()
    first = publish(who, course, package(release=1))
    before = counts()
    broken = package(release=2, extra={"articles/orphan.md": "x"})

    with pytest.raises(PackageRejected) as err:
        publish(who, course, broken)

    assert any(e.code == "file_unreferenced" for e in err.value.report.errors)
    assert counts() == before
    assert [r.uuid for r in active(course)] == [first.uuid]


def test_a_rejected_package_is_recorded_without_its_texts():
    course = make_course()

    with pytest.raises(PackageRejected):
        publish(author(), course, package(extra={"articles/orphan.md": "SECRET"}))

    event = AuditEvent.objects.get(action="content_package.rejected")
    assert "SECRET" not in str(event.data) and event.data["errors"] == 1


def test_a_failure_in_the_middle_rolls_everything_back(monkeypatch):
    course, who = make_course(), author()
    first = publish(who, course, package(release=1))
    before = counts()

    def boom(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr("modules.content_management.commands.assignments.publish_version", boom)

    with pytest.raises(RuntimeError):
        publish(who, course, package(release=2, text="# Intro 2\n"))

    assert counts() == before
    assert [r.uuid for r in active(course)] == [first.uuid]


def test_the_same_package_again_returns_the_same_release():
    course, who = make_course(), author()
    data = package(release=1)
    first = publish(who, course, data)
    before = counts()

    again = publish(who, course, data)

    assert again.uuid == first.uuid and counts() == before


def test_the_same_package_in_another_course_is_a_new_release():
    who, data = author(), package()

    first = publish(who, make_course(), data)
    second = publish(who, make_course(), data)

    assert first.uuid != second.uuid


@pytest.mark.parametrize("who", [guest(), actor(), actor("teacher"), actor("content", mfa=False), actor("admin")])
def test_without_a_content_role_with_mfa_nothing_is_created(who):
    course = make_course()

    with pytest.raises(Forbidden):
        publish(who, course, package())

    assert counts() == (0,) * 8


def test_an_unknown_course_is_not_found():
    with pytest.raises(NotFound):
        commands.publish_package(author(), uuid4(), package(), engines())

    assert counts() == (0,) * 8


def test_attachments_are_refused_before_any_write():
    raw = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package())) as src, zipfile.ZipFile(raw, "w") as out:
        manifest = yaml.safe_load(src.read("manifest.yaml"))
        manifest["attachments"] = [{"id": "slides", "name": "slides.pdf", "file": "attachments/slides.pdf"}]
        out.writestr("manifest.yaml", yaml.safe_dump(manifest))
        for name in src.namelist():
            if name != "manifest.yaml":
                out.writestr(name, src.read(name))
        out.writestr("attachments/slides.pdf", b"%PDF")

    with pytest.raises(PackageRejected) as err:
        publish(author(), make_course(), raw.getvalue())

    assert {e.code for e in err.value.report.errors} == {"attachments_unsupported"}
    assert counts() == (0,) * 8


def test_the_engine_version_comes_from_the_server():
    publish(author(), make_course(), package())

    version = AssignmentVersion.objects.get()
    template = EnvironmentTemplate.objects.get()
    assert (version.engine, version.engine_version) == ("postgresql", "18")
    assert version.environment_template_id == template.uuid


def test_publication_audits_counts_not_texts():
    course = make_course()

    ref = publish(author(), course, package(statement="HIDDEN STATEMENT\n"))

    event = AuditEvent.objects.get(action="content_release.published")
    assert event.object_uuid == ref.uuid
    assert event.data["course_uuid"] == str(course.uuid) and event.data["number"] == 1
    assert event.data["items"] == {"lectures": 1, "articles": 1, "templates": 1, "assignments": 1}
    assert len(event.data["sha256"]) == 64
    assert "HIDDEN" not in str(event.data)


def test_publication_opens_nothing_to_students():
    publish(author(), make_course(), package())

    assert AvailabilityRule.objects.count() == 0


@pytest.mark.parametrize(
    "over",
    [
        {"text": "   \n"},
        {"statement": "  \n"},
        {"script": " \n"},
        {"text": os.urandom(100_001).hex()},
        {"statement": os.urandom(50_001).hex()},
        {"script": os.urandom(50_001).hex()},
    ],
)
def test_what_the_owners_would_refuse_is_named_by_the_package_check(over):
    course = make_course()

    with pytest.raises(PackageRejected) as err:
        publish(author(), course, package(**over))

    assert {e.code for e in err.value.report.errors} & {"text_empty", "text_too_large"}
    assert counts() == (0,) * 8


def test_a_template_title_over_the_owner_limit_is_named_by_the_package_check():
    import io
    import zipfile

    raw = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package())) as src, zipfile.ZipFile(raw, "w") as out:
        manifest = yaml.safe_load(src.read("manifest.yaml"))
        manifest["templates"][0]["title"] = "т" * 101
        out.writestr("manifest.yaml", yaml.safe_dump(manifest, allow_unicode=True))
        for name in src.namelist():
            if name != "manifest.yaml":
                out.writestr(name, src.read(name))

    with pytest.raises(PackageRejected) as err:
        publish(author(), make_course(), raw.getvalue())

    assert any(e.path.endswith("templates[0].title") for e in err.value.report.errors)


def test_a_refusal_by_an_owner_becomes_a_rejected_package_with_an_audit_record(monkeypatch):
    def refuse(*args, **kwargs):
        raise ValidationError("owner says no")

    monkeypatch.setattr("modules.content_management.commands.knowledge.load_lecture", refuse)
    course = make_course()

    with pytest.raises(PackageRejected) as err:
        publish(author(), course, package())

    assert [e.code for e in err.value.report.errors] == ["owner_refused"]
    assert counts() == (0,) * 8
    assert AuditEvent.objects.filter(action="content_package.rejected").count() == 1


def test_a_failure_after_the_old_release_is_deactivated_keeps_it_active(monkeypatch):
    course, who = make_course(), author()
    first = publish(who, course, package(release=1))
    before = counts()

    def half(row):
        ContentRelease.objects.filter(course_uuid=row.course_uuid, active=True).update(active=False)
        raise RuntimeError("down")

    monkeypatch.setattr("modules.content_management.commands._activate", half)

    with pytest.raises(RuntimeError):
        publish(who, course, package(release=2, text="# Intro 2\n"))

    assert counts() == before
    assert [r.uuid for r in active(course)] == [first.uuid]


def test_a_failure_of_the_audit_record_keeps_the_old_release(monkeypatch):
    course, who = make_course(), author()
    first = publish(who, course, package(release=1))
    before = counts()

    def boom(*args, **kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr("modules.content_management.commands.audit.record", boom)

    with pytest.raises(RuntimeError):
        publish(who, course, package(release=2, text="# Intro 2\n"))

    assert counts() == before
    assert [r.uuid for r in active(course)] == [first.uuid]


def test_the_application_role_publishes_but_never_rewrites_or_deletes_a_release():
    course, who = make_course(), author()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    publish(who, course, package(release=1))
    publish(who, course, package(release=2, text="# Intro 2\n"))

    for statement in (
        "UPDATE content_management_contentrelease SET number = 9",
        "UPDATE content_management_contentrelease SET items = '[]'",
        "UPDATE content_management_contentrelease SET sha256 = 'x'",
        "DELETE FROM content_management_contentrelease",
    ):
        with pytest.raises(ProgrammingError), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)


def test_a_shared_article_gets_a_version_from_a_release_of_another_course():
    who = author()

    publish(who, make_course(), package())
    publish(who, make_course(), package(release=1, text="# Other course\n"))

    assert ReferenceArticle.objects.count() == 1 and ReferenceArticle.objects.get().current_version == 2
    assert Lecture.objects.count() == 2
