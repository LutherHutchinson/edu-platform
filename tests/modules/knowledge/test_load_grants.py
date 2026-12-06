from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, ProgrammingError, connection, transaction
from knowledge_support import content, new_article, new_lecture

pytestmark = pytest.mark.django_db


# F-KNW-08
def test_application_role_appends_versions_but_never_rewrites_or_deletes_them():
    who = content()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    lecture = new_lecture(who, uuid4(), "intro", "один")
    new_lecture(who, lecture.course_uuid, "intro", "два")
    new_article(who, "glossary")
    new_article(who, "glossary")

    for statement in (
        "UPDATE knowledge_lectureversion SET markdown = 'x'",
        "UPDATE knowledge_lectureversion SET checksum = 'x'",
        "UPDATE knowledge_referencearticleversion SET markdown = 'x'",
        "UPDATE knowledge_lecture SET slug = 'x'",
        "UPDATE knowledge_lecture SET course_uuid = gen_random_uuid()",
        "UPDATE knowledge_referencearticle SET slug = 'x'",
        "DELETE FROM knowledge_lectureversion",
        "DELETE FROM knowledge_lecture",
        "DELETE FROM knowledge_referencearticleversion",
        "DELETE FROM knowledge_referencearticle",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)


@pytest.mark.parametrize(
    ("statement", "error", "text"),
    [
        ("UPDATE knowledge_lecture SET current_version = 99", IntegrityError, "foreign key"),
        ("UPDATE knowledge_lecture SET current_version = 1", DatabaseError, "current_version"),
        ("UPDATE knowledge_referencearticle SET current_version = 99", IntegrityError, "foreign key"),
        ("UPDATE knowledge_referencearticle SET current_version = 1", DatabaseError, "current_version"),
    ],
)
def test_current_version_points_to_an_existing_version_and_never_goes_back(statement, error, text):
    who = content()
    lecture = new_lecture(who, uuid4(), "intro", "один")
    new_lecture(who, lecture.course_uuid, "intro", "два")
    new_article(who, "glossary")
    new_article(who, "glossary")
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    with pytest.raises(error, match=text), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO knowledge_lecture (uuid, created_at, updated_at, course_uuid, slug) "
        "VALUES (gen_random_uuid(), now(), now(), gen_random_uuid(), 'Bad Slug')",
        "INSERT INTO knowledge_referencearticle (uuid, created_at, updated_at, slug) "
        "VALUES (gen_random_uuid(), now(), now(), '-bad')",
    ],
)
def test_database_refuses_malformed_slugs(statement):
    with pytest.raises(IntegrityError, match="slug"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(statement)


def test_database_refuses_malformed_checksums():
    lecture = new_lecture(content(), uuid4(), "intro")

    with pytest.raises(IntegrityError, match="checksum"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO knowledge_lectureversion (created_at, lecture_id, number, markdown, checksum) "
                "SELECT now(), id, 2, 'x', 'ABC' FROM knowledge_lecture WHERE uuid = %s",
                [lecture.uuid],
            )
