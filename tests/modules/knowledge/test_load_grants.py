from uuid import uuid4

import pytest
from django.db import ProgrammingError, connection, transaction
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
