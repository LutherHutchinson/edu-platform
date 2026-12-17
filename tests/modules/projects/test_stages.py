"""WORK-M1B-004, срез 4: сдача и закрытие этапа, критерии S1-S10"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cluster_support import clean_cluster, run_provision  # noqa: F401
from course_support import enroll, make_offering, make_teacher
from django.apps import apps
from django.db import ProgrammingError, connection, transaction
from people import guest
from project_support import group_teacher, setup, stranger

from modules.audit.models import AuditEvent
from modules.courses.models import Enrollment
from modules.environments import queries as environments
from modules.environments.models import Environment, Snapshot
from modules.projects import commands, queries
from modules.projects.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.projects.models import StageClosure, StageSubmission

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

DUE = datetime(2027, 6, 1, tzinfo=UTC)


def ready():
    offering, teacher, student = setup()
    project = commands.open_project(student, offering.uuid)
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    stage = commands.add_stage(teacher, offering.uuid, 1, "Проектирование", DUE)
    return offering, teacher, student, project, stage


def grade_rows():
    return {m.__name__: m.objects.count() for m in apps.get_app_config("assessment").get_models()}


def test_the_student_submits_a_stage_with_a_snapshot_and_a_note():
    _, _, student, project, stage = ready()

    sub = commands.submit_stage(student, project.uuid, stage.uuid, "ER-диаграмма готова")

    assert (sub.stage, sub.note, sub.generation, sub.size > 0) == (stage.uuid, "ER-диаграмма готова", 1, True)
    assert Snapshot.objects.get(uuid=sub.snapshot).status == "ready"
    assert Environment.objects.get().frozen_by is None


def test_an_empty_note_is_allowed_and_a_repeat_returns_the_same_submission():
    _, _, student, project, stage = ready()

    first = commands.submit_stage(student, project.uuid, stage.uuid, "")
    again = commands.submit_stage(student, project.uuid, stage.uuid, "другая заметка")

    assert again.uuid == first.uuid and again.note == ""
    assert StageSubmission.objects.count() == 1 and Snapshot.objects.count() == 1


def test_a_foreign_unknown_or_other_offering_stage_is_not_found():
    offering, teacher, student, project, _ = ready()
    other = make_offering(1)
    foreign = commands.add_stage(make_teacher(other), other.uuid, 1, "Чужой", DUE)

    for stage in (foreign.uuid, uuid4()):
        with pytest.raises(NotFound):
            commands.submit_stage(student, project.uuid, stage, "x")
    assert StageSubmission.objects.count() == 0 and Environment.objects.get().frozen_by is None


@pytest.mark.parametrize(
    "note",
    [
        "a\x00b",
        "x" * 2001,
        "\ud800",
        "a\x07b",
        5,
        ["x"],
        "a\u200bb",
        "a\u202eb",
        "a\u2028b",
        "a\x85b",
        "a\rb",
        "x" * 2000 + "y",
    ],
)
def test_a_bad_note_is_refused(note):
    _, _, student, project, stage = ready()

    with pytest.raises(ValidationError):
        commands.submit_stage(student, project.uuid, stage.uuid, note)
    assert StageSubmission.objects.count() == 0


def test_a_multiline_note_is_kept():
    _, _, student, project, stage = ready()

    sub = commands.submit_stage(student, project.uuid, stage.uuid, "строка 1\r\nстрока 2")

    assert sub.note == "строка 1\nстрока 2"


def test_only_the_owner_with_an_active_enrollment_submits():
    offering, teacher, student, project, stage = ready()
    other = enroll(offering, teacher)
    commands.open_project(other, offering.uuid)

    for who in (other, teacher, stranger()):
        with pytest.raises((NotFound, Forbidden)):
            commands.submit_stage(who, project.uuid, stage.uuid, "чужая")
    with pytest.raises(Forbidden):
        commands.submit_stage(guest(), project.uuid, stage.uuid, "гость")
    assert StageSubmission.objects.count() == 0


def test_the_teacher_closes_a_stage_once_and_the_student_can_no_longer_submit():
    _, teacher, student, project, stage = ready()

    first = commands.close_stage(teacher, project.uuid, stage.uuid)
    again = commands.close_stage(teacher, project.uuid, stage.uuid)

    assert again.uuid == first.uuid and StageClosure.objects.count() == 1
    assert AuditEvent.objects.filter(action="project.stage_closed").count() == 1
    with pytest.raises(Conflict):
        commands.submit_stage(student, project.uuid, stage.uuid, "поздно")
    assert StageSubmission.objects.count() == 0


def test_a_closed_stage_keeps_an_earlier_submission():
    _, teacher, student, project, stage = ready()
    sub = commands.submit_stage(student, project.uuid, stage.uuid, "до закрытия")

    commands.close_stage(teacher, project.uuid, stage.uuid)

    assert [s.uuid for s in queries.list_submissions(student, project.uuid)] == [sub.uuid]


def test_only_the_area_teacher_closes_and_only_that_students_stage():
    offering, teacher, student, project, stage = ready()
    other = enroll(offering, teacher)
    other_project = commands.open_project(other, offering.uuid)

    for who in (student, group_teacher(offering, 1), stranger(), make_teacher(make_offering(1))):
        with pytest.raises((NotFound, Forbidden)):
            commands.close_stage(who, project.uuid, stage.uuid)
    with pytest.raises(Forbidden):
        commands.close_stage(guest(), project.uuid, stage.uuid)
    commands.close_stage(teacher, project.uuid, stage.uuid)

    assert [c.project for c in queries.list_closures(teacher, project.uuid)] == [project.uuid]
    assert queries.list_closures(teacher, other_project.uuid) == ()


def test_closing_an_unknown_stage_or_project_is_refused_alike():
    offering, teacher, student, project, stage = ready()
    other = make_offering(1)
    foreign = commands.add_stage(make_teacher(other), other.uuid, 1, "Чужой", DUE)

    for call in (
        lambda: commands.close_stage(teacher, project.uuid, uuid4()),
        lambda: commands.close_stage(teacher, project.uuid, foreign.uuid),
        lambda: commands.close_stage(teacher, uuid4(), stage.uuid),
    ):
        with pytest.raises(NotFound):
            call()
    assert StageClosure.objects.count() == 0


def test_submitting_and_closing_never_touch_the_grades():
    _, teacher, student, project, stage = ready()
    before = grade_rows()

    commands.submit_stage(student, project.uuid, stage.uuid, "готово")
    commands.close_stage(teacher, project.uuid, stage.uuid)

    assert grade_rows() == before


def test_a_restore_does_not_change_the_submission():
    _, _, student, project, stage = ready()
    point = commands.create_checkpoint(student, project.uuid, "точка")
    sub = commands.submit_stage(student, project.uuid, stage.uuid, "сдано")

    moved = commands.restore_checkpoint(student, project.uuid, point.uuid)
    run_provision(moved, moved.generation)

    assert [s.uuid for s in queries.list_submissions(student, project.uuid)] == [sub.uuid]
    assert Snapshot.objects.get(uuid=sub.snapshot).status == "ready"
    assert environments.find_project(student, project.uuid).generation == 2


def test_submissions_and_closures_are_seen_by_the_owner_and_the_area_teacher_only():
    offering, teacher, student, project, stage = ready()
    commands.submit_stage(student, project.uuid, stage.uuid, "сдано")
    commands.close_stage(teacher, project.uuid, stage.uuid)

    for who in (student, teacher):
        assert len(queries.list_submissions(who, project.uuid)) == 1
        assert len(queries.list_closures(who, project.uuid)) == 1
    for who in (stranger(), group_teacher(offering, 1)):
        for call in (queries.list_submissions, queries.list_closures):
            with pytest.raises((NotFound, Forbidden)):
                call(who, project.uuid)


def test_the_records_only_grow_and_are_audited():
    _, teacher, student, project, stage = ready()
    commands.submit_stage(student, project.uuid, stage.uuid, "сдано")
    commands.close_stage(teacher, project.uuid, stage.uuid)

    assert {"project.stage_submitted", "project.stage_closed"} <= set(
        AuditEvent.objects.values_list("action", flat=True)
    )
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        for table in ("projects_stagesubmission", "projects_stageclosure"):
            for statement in (f"UPDATE {table} SET created_at = now()", f"DELETE FROM {table}"):
                with pytest.raises(ProgrammingError), transaction.atomic():
                    cur.execute(statement)


def test_exactly_the_limit_and_a_tab_are_accepted():
    _, _, student, project, stage = ready()

    sub = commands.submit_stage(student, project.uuid, stage.uuid, "\tтаб\n" + "x" * 1990)

    assert len(sub.note) <= 2000 and sub.note.startswith("таб")


def test_a_repeat_returns_the_same_submission_even_when_the_environment_is_not_ready():
    _, _, student, project, stage = ready()
    first = commands.submit_stage(student, project.uuid, stage.uuid, "сдано")
    Environment.objects.update(status="failed")

    assert commands.submit_stage(student, project.uuid, stage.uuid, "ещё").uuid == first.uuid


def test_a_repeat_on_a_closed_stage_does_not_freeze_the_database(monkeypatch):
    _, teacher, student, project, stage = ready()
    commands.close_stage(teacher, project.uuid, stage.uuid)
    frozen = []
    monkeypatch.setattr("modules.environments.commands.freeze", lambda *a: frozen.append(a))

    with pytest.raises(Conflict):
        commands.submit_stage(student, project.uuid, stage.uuid, "поздно")

    assert frozen == []


def test_a_busy_or_failed_environment_leaves_nothing_frozen_and_no_submission():
    _, _, student, project, stage = ready()
    Environment.objects.update(status="failed")

    with pytest.raises(Conflict):
        commands.submit_stage(student, project.uuid, stage.uuid, "x")

    assert StageSubmission.objects.count() == 0 and Environment.objects.get().frozen_by is None


def test_closing_during_the_snapshot_refuses_the_submission(monkeypatch):
    from modules.environments import commands as env_commands

    _, teacher, student, project, stage = ready()
    real = env_commands.snapshot

    def snapshot_then_close(*args):
        snap = real(*args)
        commands.close_stage(teacher, project.uuid, stage.uuid)
        return snap

    monkeypatch.setattr("modules.environments.commands.snapshot", snapshot_then_close)
    with pytest.raises(Conflict):
        commands.submit_stage(student, project.uuid, stage.uuid, "поздно")

    assert StageSubmission.objects.count() == 0 and Environment.objects.get().frozen_by is None


def test_a_student_with_a_finished_enrollment_does_not_submit():
    _, _, student, project, stage = ready()
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")

    with pytest.raises(NotFound):
        commands.submit_stage(student, project.uuid, stage.uuid, "x")


def test_a_teacher_without_mfa_does_not_close():
    from dataclasses import replace

    _, teacher, _, project, stage = ready()

    with pytest.raises((Forbidden, NotFound)):
        commands.close_stage(replace(teacher, mfa_passed=False), project.uuid, stage.uuid)
    assert StageClosure.objects.count() == 0
