from uuid import uuid4

import pytest
from assignment_support import make_course
from course_support import enroll, interval, make_invite, make_offering, make_student, make_teacher
from knowledge_support import content, new_article, new_lecture
from people import guest

from modules.audit.models import AuditEvent
from modules.courses import commands as courses
from modules.courses.contracts import Target
from modules.courses.exceptions import Forbidden, NotFound, ValidationError
from workflows import materials

pytestmark = pytest.mark.django_db


def setup():
    course = make_course()
    offering = make_offering(2, course=course)
    teacher = make_teacher(offering)
    lecture = new_lecture(content(), course.uuid, "intro", "# Лекция")
    article = new_article(content(), "glossary", "# Статья")
    return offering, teacher, lecture, article


def open_target(teacher, offering, kind, target_uuid, group=0, window=None):
    opens, closes = window or interval(start=-1, hours=2)
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[group], Target(kind, target_uuid), opens, closes, None
    )


# F-KNW-13
def test_enrolled_student_opens_lecture_and_article():
    offering, teacher, lecture, article = setup()
    open_target(teacher, offering, "lecture", lecture.uuid)
    open_target(teacher, offering, "article", article.uuid)
    student = enroll(offering, teacher)

    page = materials.open_lecture(student, offering.uuid, lecture.uuid)
    ref = materials.open_article(student, offering.uuid, article.uuid)

    assert (page.uuid, page.slug, "<h1>Лекция</h1>" in page.html) == (lecture.uuid, "intro", True)
    assert (ref.uuid, "<h1>Статья</h1>" in ref.html) == (article.uuid, True)


# F-KNW-14
def test_every_refusal_looks_the_same():
    offering, teacher, lecture, article = setup()
    open_target(teacher, offering, "lecture", lecture.uuid)
    open_target(teacher, offering, "article", article.uuid, window=interval(start=2, hours=1))
    student, other_group = enroll(offering, teacher), enroll(offering, teacher, group=1)
    pending = make_student()
    courses.request_join(pending, make_invite(offering, teacher).code)
    foreign = new_lecture(content(), uuid4(), "foreign")
    open_target(teacher, offering, "lecture", foreign.uuid)
    ghost = uuid4()
    open_target(teacher, offering, "lecture", ghost)
    cases = [
        (make_student(), "lecture", lecture.uuid),
        (other_group, "lecture", lecture.uuid),
        (pending, "lecture", lecture.uuid),
        (student, "article", article.uuid),
        (student, "lecture", uuid4()),
        (student, "lecture", ghost),
        (student, "lecture", foreign.uuid),
    ]
    seen = set()

    for who, kind, uuid in cases:
        read = materials.open_lecture if kind == "lecture" else materials.open_article
        with pytest.raises(NotFound) as err:
            read(who, offering.uuid, uuid)
        seen.add((type(err.value), str(err.value)))

    assert len(seen) == 1


def test_closed_after_the_interval_and_without_rule():
    offering, teacher, lecture, _ = setup()
    student = enroll(offering, teacher)

    with pytest.raises(NotFound):
        materials.open_lecture(student, offering.uuid, lecture.uuid)
    open_target(teacher, offering, "lecture", lecture.uuid)
    assert materials.open_lecture(student, offering.uuid, lecture.uuid).uuid == lecture.uuid
    open_target_closed = interval(start=-5, hours=1)
    courses.set_availability(
        teacher, offering.uuid, offering.group_uuids[0], Target("lecture", lecture.uuid), *open_target_closed, 1
    )
    with pytest.raises(NotFound):
        materials.open_lecture(student, offering.uuid, lecture.uuid)


# F-KNW-15
def test_opening_writes_no_events():
    offering, teacher, lecture, _ = setup()
    open_target(teacher, offering, "lecture", lecture.uuid)
    student = enroll(offering, teacher)
    events = AuditEvent.objects.count()

    materials.open_lecture(student, offering.uuid, lecture.uuid)

    assert AuditEvent.objects.count() == events


# F-KNW-16
def test_guest_and_malformed_ids():
    offering, teacher, lecture, _ = setup()
    student = enroll(offering, teacher)

    with pytest.raises(Forbidden):
        materials.open_lecture(guest(), offering.uuid, lecture.uuid)
    with pytest.raises(ValidationError):
        materials.open_lecture(student, offering.uuid, "x")
    with pytest.raises(ValidationError):
        materials.open_lecture(student, "x", lecture.uuid)
    with pytest.raises(NotFound):
        materials.open_lecture(student, uuid4(), lecture.uuid)


def test_teacher_without_enrollment_gets_not_found():
    offering, teacher, lecture, _ = setup()
    open_target(teacher, offering, "lecture", lecture.uuid)

    with pytest.raises(NotFound):
        materials.open_lecture(teacher, offering.uuid, lecture.uuid)
