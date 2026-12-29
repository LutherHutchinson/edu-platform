"""WORK-M1B-004, срез 3: контрольные точки проекта, критерии K1, K7-K11"""

from uuid import uuid4

import pytest
from cluster_support import clean_cluster, connect_as, db_of, run_provision  # noqa: F401
from course_support import enroll, make_offering, make_teacher
from django.db import ProgrammingError, connection, transaction
from people import guest
from project_support import group_teacher, setup, stranger

from modules.audit.models import AuditEvent
from modules.courses.models import Enrollment
from modules.environments import queries as environments
from modules.environments.exceptions import Unavailable
from modules.environments.models import Environment
from modules.projects import commands, contracts, queries
from modules.projects.exceptions import Conflict, Forbidden, NotFound, ValidationError
from modules.projects.models import ProjectCheckpoint

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]


def sql(ref, *statements):
    with connect_as(db_of(ref)) as conn:
        out = None
        for text in statements:
            cur = conn.execute(text)
            out = cur.fetchall() if cur.description else None
        return out


def ready():
    offering, teacher, student = setup()
    project = commands.open_project(student, offering.uuid)
    ref = commands.open_environment(student, project.uuid, "postgresql")
    run_provision(ref, ref.generation)
    return offering, teacher, student, project, environments.find_project(student, project.uuid)


def test_the_owner_makes_a_checkpoint_and_the_area_teacher_sees_it():
    offering, teacher, student, project, env = ready()

    point = commands.create_checkpoint(student, project.uuid, "до миграции")

    assert (point.label, point.generation, point.size > 0) == ("до миграции", 1, True)
    assert Environment.objects.get().frozen_by is None
    for who in (student, teacher):
        assert [p.uuid for p in queries.list_checkpoints(who, project.uuid)] == [point.uuid]
    with pytest.raises((NotFound, Forbidden)):
        queries.list_checkpoints(group_teacher(offering, 1), project.uuid)


def test_restore_brings_back_the_data_and_is_audited():
    _, _, student, project, env = ready()
    sql(env, "CREATE TABLE t (id int)", "INSERT INTO t VALUES (1)")
    point = commands.create_checkpoint(student, project.uuid, "точка")
    sql(env, "INSERT INTO t VALUES (2)")

    moved = commands.restore_checkpoint(student, project.uuid, point.uuid)
    run_provision(moved, moved.generation)

    assert sql(environments.find_project(student, project.uuid), "SELECT count(*) FROM t")[0][0] == 1
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"project.checkpoint_created", "project.checkpoint_restored"} <= actions


def test_the_limit_of_checkpoints_is_kept(monkeypatch):
    _, _, student, project, _ = ready()
    monkeypatch.setattr(contracts, "CHECKPOINT_LIMIT", 2)
    commands.create_checkpoint(student, project.uuid, "один")
    commands.create_checkpoint(student, project.uuid, "два")

    with pytest.raises(Conflict):
        commands.create_checkpoint(student, project.uuid, "три")

    assert ProjectCheckpoint.objects.count() == 2
    assert Environment.objects.get().frozen_by is None


def test_a_failed_snapshot_leaves_nothing_frozen(monkeypatch):
    _, _, student, project, _ = ready()

    def broken(*args):
        raise Unavailable("copy failed")

    monkeypatch.setattr("modules.environments.commands.snapshot", broken)
    with pytest.raises(Unavailable):
        commands.create_checkpoint(student, project.uuid, "точка")

    assert ProjectCheckpoint.objects.count() == 0
    assert Environment.objects.get().frozen_by is None


def test_an_open_student_transaction_blocks_the_checkpoint_and_nothing_stays_frozen():
    _, _, student, project, env = ready()

    with connect_as(db_of(env), autocommit=False) as conn:
        conn.execute("SELECT 1")
        with pytest.raises(Conflict):
            commands.create_checkpoint(student, project.uuid, "точка")
    assert ProjectCheckpoint.objects.count() == 0
    assert Environment.objects.get().frozen_by is None


def test_without_an_environment_there_is_no_checkpoint():
    offering, _, student = setup()
    project = commands.open_project(student, offering.uuid)

    with pytest.raises(NotFound):
        commands.create_checkpoint(student, project.uuid, "точка")


def test_only_the_owner_with_an_active_enrollment_works_with_checkpoints():
    offering, teacher, student, project, _ = ready()
    point = commands.create_checkpoint(student, project.uuid, "точка")
    other = enroll(offering, teacher)
    commands.open_project(other, offering.uuid)

    for who in (other, teacher, stranger(), make_teacher(make_offering(1))):
        with pytest.raises((NotFound, Forbidden)):
            commands.create_checkpoint(who, project.uuid, "чужая")
        with pytest.raises((NotFound, Forbidden)):
            commands.restore_checkpoint(who, project.uuid, point.uuid)
    with pytest.raises(Forbidden):
        commands.create_checkpoint(guest(), project.uuid, "гость")
    Enrollment.objects.filter(user_id=student.user_uuid).update(status="withdrawn")
    with pytest.raises(NotFound):
        commands.restore_checkpoint(student, project.uuid, point.uuid)
    assert ProjectCheckpoint.objects.count() == 1


def test_a_foreign_and_an_unknown_checkpoint_are_refused_alike():
    offering, teacher, student, project, _ = ready()
    other = enroll(offering, teacher)
    other_project = commands.open_project(other, offering.uuid)
    commands.open_environment(other, other_project.uuid, "postgresql")
    run_provision(
        environments.find_project(other, other_project.uuid),
        environments.find_project(other, other_project.uuid).generation,
    )
    foreign = commands.create_checkpoint(other, other_project.uuid, "чужая")

    for target in (foreign.uuid, uuid4()):
        with pytest.raises(NotFound):
            commands.restore_checkpoint(student, project.uuid, target)
    assert Environment.objects.filter(current_generation=1).count() == 2


@pytest.mark.parametrize("label", ["", "   ", "x" * 101, "a\x00b", "a\nb", None, 5, "ㅤ"])
def test_a_bad_label_is_refused(label):
    _, _, student, project, _ = ready()

    with pytest.raises(ValidationError):
        commands.create_checkpoint(student, project.uuid, label)

    assert ProjectCheckpoint.objects.count() == 0 and Environment.objects.get().frozen_by is None


def test_the_history_of_checkpoints_only_grows():
    _, _, student, project, _ = ready()
    commands.create_checkpoint(student, project.uuid, "точка")

    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")
        for statement in (
            "UPDATE projects_projectcheckpoint SET label = 'x'",
            "DELETE FROM projects_projectcheckpoint",
        ):
            with pytest.raises(ProgrammingError), transaction.atomic():
                cur.execute(statement)
