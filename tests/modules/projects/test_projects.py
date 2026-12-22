"""Проект, темы, этапы и права (WORK-M1B-004, срез 1)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from course_support import enroll, make_offering, make_teacher
from django.db import IntegrityError, transaction
from django.utils import timezone
from people import guest
from project_support import group_teacher, setup, stranger, topic

from modules.audit.models import AuditEvent
from modules.projects import commands, queries
from modules.projects.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.projects.models import Project, ProjectContextChange, ProjectStage, ProjectTopic

pytestmark = pytest.mark.django_db


def opened():
    offering, teacher, student = setup()
    return offering, teacher, student, commands.open_project(student, offering.uuid)


def test_an_enrolled_student_opens_one_project_without_topic_and_context():
    offering, _, student = setup()

    ref = commands.open_project(student, offering.uuid)

    assert ref.user == student.user_uuid and ref.offering == offering.uuid
    assert (ref.topic, ref.topic_confirmed, ref.context) == (None, False, None)
    assert Project.objects.count() == 1


def test_opening_again_returns_the_same_project():
    offering, _, student = setup()

    first = commands.open_project(student, offering.uuid)
    again = commands.open_project(student, offering.uuid)

    assert again.uuid == first.uuid and Project.objects.count() == 1


def test_the_database_allows_one_project_per_enrollment():
    _, _, _, ref = opened()
    row = Project.objects.get()

    with pytest.raises(IntegrityError), transaction.atomic():
        Project.objects.create(
            enrollment_uuid=row.enrollment_uuid, offering_uuid=row.offering_uuid, user_uuid=row.user_uuid
        )


def test_without_an_active_enrollment_nothing_opens():
    offering, teacher, _ = setup()
    other_offering = make_offering(1)

    for who in (stranger(), enroll(other_offering, make_teacher(other_offering)), teacher):
        with pytest.raises(NotFound):
            commands.open_project(who, offering.uuid)
    with pytest.raises(Forbidden):
        commands.open_project(guest(), offering.uuid)
    assert Project.objects.count() == 0


def test_a_withdrawn_student_does_not_open_a_project():
    offering, _, student = setup()
    from modules.courses.models import Enrollment

    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")

    with pytest.raises(NotFound):
        commands.open_project(student, offering.uuid)


def test_only_a_teacher_of_the_offering_adds_topics():
    offering, teacher, student = setup()
    other = make_offering(1)

    ref = commands.add_topic(teacher, offering.uuid, "  Интернет-магазин ")

    assert ref.title == "Интернет-магазин"
    for who in (student, stranger()):
        with pytest.raises((Forbidden, NotFound)):
            commands.add_topic(who, offering.uuid, "Другая")
    with pytest.raises((Forbidden, NotFound)):
        commands.add_topic(make_teacher(other), offering.uuid, "Чужая")
    with pytest.raises(Forbidden):
        commands.add_topic(guest(), offering.uuid, "Гость")
    assert ProjectTopic.objects.count() == 1


def test_the_same_topic_title_returns_the_same_topic():
    offering, teacher, _ = setup()

    assert topic(teacher, offering).uuid == topic(teacher, offering).uuid
    assert ProjectTopic.objects.count() == 1


@pytest.mark.parametrize("title", ["", "   ", "x" * 201, "a\x00b", "a\nb", None, 5])
def test_a_bad_topic_title_is_refused(title):
    offering, teacher, _ = setup()

    with pytest.raises(ValidationError):
        commands.add_topic(teacher, offering.uuid, title)


def test_a_student_chooses_a_topic_of_the_offering_until_it_is_confirmed():
    offering, teacher, student, project = opened()
    first, second = topic(teacher, offering, "Первая"), topic(teacher, offering, "Вторая")

    one = commands.choose_topic(student, project.uuid, first.uuid)
    two = commands.choose_topic(student, project.uuid, second.uuid)

    assert one.topic == first.uuid and two.topic == second.uuid and two.topic_confirmed is False


def test_a_topic_of_another_offering_cannot_be_chosen():
    offering, teacher, student, project = opened()
    other = make_offering(1)
    foreign = topic(make_teacher(other), other, "Чужая")

    with pytest.raises(NotFound):
        commands.choose_topic(student, project.uuid, foreign.uuid)
    assert Project.objects.get().topic_id is None


def test_the_topic_of_someone_elses_project_cannot_be_chosen():
    offering, teacher, student, project = opened()
    t = topic(teacher, offering)

    with pytest.raises(NotFound):
        commands.choose_topic(stranger(), project.uuid, t.uuid)


def test_the_teacher_confirms_and_then_the_student_cannot_change_the_topic():
    offering, teacher, student, project = opened()
    first, second = topic(teacher, offering, "Первая"), topic(teacher, offering, "Вторая")
    commands.choose_topic(student, project.uuid, first.uuid)

    done = commands.confirm_topic(teacher, project.uuid)

    assert done.topic_confirmed is True
    with pytest.raises(Conflict):
        commands.choose_topic(student, project.uuid, second.uuid)
    assert Project.objects.get().topic.uuid == first.uuid


def test_nothing_to_confirm_without_a_chosen_topic():
    _, teacher, _, project = opened()

    with pytest.raises(ValidationError):
        commands.confirm_topic(teacher, project.uuid)


def test_confirming_belongs_to_a_teacher_of_the_students_area():
    offering, teacher, student, project = opened()
    commands.choose_topic(student, project.uuid, topic(teacher, offering).uuid)
    other_group = group_teacher(offering, 1)
    foreign = make_teacher(make_offering(1))

    for who in (other_group, foreign, stranger()):
        with pytest.raises((NotFound, Forbidden)):
            commands.confirm_topic(who, project.uuid)
    with pytest.raises(Forbidden):
        commands.confirm_topic(student, project.uuid)
    assert commands.confirm_topic(group_teacher(offering, 0), project.uuid).topic_confirmed is True


def test_the_teacher_assigns_and_changes_the_context_with_a_reason_and_history():
    offering, teacher, _, project = opened()

    one = commands.assign_context(teacher, project.uuid, "apk", "выбор студента на консультации")
    two = commands.assign_context(teacher, project.uuid, "digital_services", "перевод по заявлению")

    assert (one.context, two.context) == ("apk", "digital_services")
    rows = list(ProjectContextChange.objects.order_by("id").values_list("context_from", "context_to", "reason"))
    assert rows == [
        (None, "apk", "выбор студента на консультации"),
        ("apk", "digital_services", "перевод по заявлению"),
    ]
    events = AuditEvent.objects.filter(action="project.context_changed")
    assert events.count() == 2 and events.first().reason


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501, "a\x00b", None])
def test_a_context_change_needs_a_proper_reason(reason):
    _, teacher, _, project = opened()

    with pytest.raises(ValidationError):
        commands.assign_context(teacher, project.uuid, "apk", reason)
    assert ProjectContextChange.objects.count() == 0


@pytest.mark.parametrize("context", ["", "APK", "other", None, 5])
def test_an_unknown_context_is_refused(context):
    _, teacher, _, project = opened()

    with pytest.raises(ValidationError):
        commands.assign_context(teacher, project.uuid, context, "причина")


def test_the_same_context_again_is_refused():
    _, teacher, _, project = opened()
    commands.assign_context(teacher, project.uuid, "apk", "причина")

    with pytest.raises(ValidationError):
        commands.assign_context(teacher, project.uuid, "apk", "ещё раз")
    assert ProjectContextChange.objects.count() == 1


def test_a_student_cannot_set_the_context_of_their_own_project():
    _, _, student, project = opened()

    with pytest.raises(Forbidden):
        commands.assign_context(student, project.uuid, "apk", "хочу")
    assert Project.objects.get().context is None


def test_the_context_of_a_project_outside_the_teachers_area_is_not_changed():
    offering, _, _, project = opened()

    with pytest.raises((NotFound, Forbidden)):
        commands.assign_context(group_teacher(offering, 1), project.uuid, "apk", "причина")
    assert Project.objects.get().context is None


def test_my_project_is_only_my_own():
    offering, teacher, student, project = opened()
    other = enroll(offering, teacher)
    commands.open_project(other, offering.uuid)

    mine = queries.my_project(student, offering.uuid)

    assert mine.uuid == project.uuid
    assert queries.my_project(stranger(), offering.uuid) is None


def test_a_teacher_lists_only_the_projects_of_their_area():
    offering, teacher, student = setup()
    other_group = enroll(offering, teacher, group=1)
    commands.open_project(student, offering.uuid)
    commands.open_project(other_group, offering.uuid)

    both = {p.user for p in queries.offering_projects(teacher, offering.uuid)}
    first = {p.user for p in queries.offering_projects(group_teacher(offering, 0), offering.uuid)}

    assert both == {student.user_uuid, other_group.user_uuid} and first == {student.user_uuid}
    with pytest.raises((Forbidden, NotFound)):
        queries.offering_projects(student, offering.uuid)


def test_the_history_is_visible_to_the_owner_and_the_area_teacher_only():
    offering, teacher, student, project = opened()
    commands.assign_context(teacher, project.uuid, "apk", "причина")

    assert [c.context_to for c in queries.context_history(student, project.uuid)] == ["apk"]
    assert [c.reason for c in queries.context_history(teacher, project.uuid)] == ["причина"]
    for who in (stranger(), group_teacher(offering, 1)):
        with pytest.raises((NotFound, Forbidden)):
            queries.context_history(who, project.uuid)


def test_topics_and_stages_are_visible_to_the_offering_only():
    offering, teacher, student = setup()
    topic(teacher, offering)
    commands.add_stage(teacher, offering.uuid, 1, "Проектирование", None)

    assert [t.title for t in queries.list_topics(student, offering.uuid)] == ["Интернет-магазин"]
    assert [s.title for s in queries.list_stages(student, offering.uuid)] == ["Проектирование"]
    for who in (stranger(), make_teacher(make_offering(1))):
        with pytest.raises((NotFound, Forbidden)):
            queries.list_stages(who, offering.uuid)
        with pytest.raises((NotFound, Forbidden)):
            queries.list_topics(who, offering.uuid)


def test_stages_are_added_by_the_teacher_with_a_unique_position():
    offering, teacher, student = setup()
    due = timezone.now() + timedelta(days=30)

    ref = commands.add_stage(teacher, offering.uuid, 1, "Проектирование", due)

    assert (ref.position, ref.title, ref.due_at) == (1, "Проектирование", due)
    with pytest.raises(Conflict):
        commands.add_stage(teacher, offering.uuid, 1, "Другой", None)
    with pytest.raises(Forbidden):
        commands.add_stage(student, offering.uuid, 2, "Своё", None)
    assert ProjectStage.objects.count() == 1


NAIVE = datetime(2027, 1, 1)
BAD_STAGES = [
    (0, "Этап", None),
    (-1, "Этап", None),
    (101, "Этап", None),
    ("1", "Этап", None),
    (True, "Этап", None),
    (1, "", None),
    (1, "x" * 201, None),
    (1, "a\x00", None),
    (1, "Этап", "завтра"),
    (1, "Этап", NAIVE),
]


@pytest.mark.parametrize("position, title, due", BAD_STAGES)
def test_a_bad_stage_is_refused(position, title, due):
    offering, teacher, _ = setup()

    with pytest.raises(ValidationError):
        commands.add_stage(teacher, offering.uuid, position, title, due)
    assert ProjectStage.objects.count() == 0


def test_opening_a_project_is_audited():
    offering, _, student = setup()

    commands.open_project(student, offering.uuid)

    assert AuditEvent.objects.filter(action="project.opened").count() == 1
    commands.open_project(student, offering.uuid)
    assert AuditEvent.objects.filter(action="project.opened").count() == 1


def _outcome(action, uuid):
    try:
        action(uuid)
    except Exception as err:  # noqa: BLE001 - сравниваем тип отказа, а не причину
        return type(err)
    return None


def test_a_known_and_an_unknown_project_get_the_same_refusal():
    offering, teacher, student, project = opened()
    t = topic(teacher, offering)
    commands.choose_topic(student, project.uuid, t.uuid)
    unknown = uuid4()
    callers = {
        "stranger": stranger(),
        "other student": enroll(offering, teacher),
        "foreign teacher": make_teacher(make_offering(1)),
        "group teacher": group_teacher(offering, 1),
    }

    for name, who in callers.items():
        for action in (
            lambda uuid, who=who: commands.confirm_topic(who, uuid),
            lambda uuid, who=who: commands.assign_context(who, uuid, "apk", "причина"),
            lambda uuid, who=who: queries.context_history(who, uuid),
        ):
            known, missing = _outcome(action, project.uuid), _outcome(action, unknown)
            assert known is not None and known == missing, name


@pytest.mark.parametrize("title", ["ㅤ", "⠀", "ㅤa" * 0 + "​", "  ㅤ  "])
def test_a_visually_empty_name_is_refused(title):
    offering, teacher, _ = setup()

    with pytest.raises(ValidationError):
        commands.add_topic(teacher, offering.uuid, title)


def test_a_title_and_its_unicode_twin_are_one_topic():
    offering, teacher, _ = setup()

    first = commands.add_topic(teacher, offering.uuid, "Café")
    second = commands.add_topic(teacher, offering.uuid, "Café")

    assert first.uuid == second.uuid


def test_the_history_table_refuses_unknown_contexts_and_empty_reasons():
    _, teacher, _, project = opened()
    row = Project.objects.get()

    for kwargs in (
        {"context_to": "other", "reason": "причина"},
        {"context_to": "apk", "context_from": "other", "reason": "причина"},
        {"context_to": "apk", "reason": ""},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            ProjectContextChange.objects.create(project=row, actor_uuid=teacher.user_uuid, **kwargs)


def test_a_project_and_a_query_with_a_bad_offering_id_are_refused():
    _, teacher, student, _ = opened()

    for call in (lambda: queries.my_project(student, "x"), lambda: queries.offering_projects(teacher, "x")):
        with pytest.raises(ValidationError):
            call()


@pytest.mark.parametrize(
    "due", [datetime(1, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, tzinfo=UTC), datetime(1999, 12, 31, tzinfo=UTC)]
)
def test_a_stage_deadline_outside_the_sane_range_is_refused(due):
    offering, teacher, _ = setup()

    with pytest.raises(ValidationError):
        commands.add_stage(teacher, offering.uuid, 1, "Этап", due)
    assert ProjectStage.objects.count() == 0
