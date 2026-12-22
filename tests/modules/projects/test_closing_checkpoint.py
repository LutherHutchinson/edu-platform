"""WORK-M1B-004, срез 8: контрольная точка перед закрытием этапа, критерии T1-T5, C1"""

from datetime import UTC, datetime

import pytest
from cluster_support import clean_cluster, connect_as, db_of, run_provision  # noqa: F401
from project_support import group_teacher, setup

from modules.audit.models import AuditEvent
from modules.environments import commands as env_commands
from modules.environments import queries as environments
from modules.environments.exceptions import Unavailable
from modules.environments.models import Environment, Snapshot
from modules.projects import commands, contracts, queries
from modules.projects.exceptions import Conflict, NotFound
from modules.projects.models import Project, ProjectCheckpoint, ProjectStage, StageClosure, StageSubmission

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("clean_cluster")]

DUE = datetime(2027, 6, 1, tzinfo=UTC)


class Stage:
    def __init__(self, build=True):
        self.offering, self.teacher, self.student = setup()
        self.project = commands.open_project(self.student, self.offering.uuid)
        self.stage = commands.add_stage(self.teacher, self.offering.uuid, 3, "Схема", DUE)
        if build:
            commands.open_environment(self.student, self.project.uuid, "postgresql")
            run_provision(self.env(), self.env().generation)

    def env(self):
        return environments.find_project(self.student, self.project.uuid)

    def close(self):
        return commands.close_stage(self.teacher, self.project.uuid, self.stage.uuid)

    def row(self):
        return Project.objects.get(uuid=self.project.uuid)

    def stage_row(self):
        return ProjectStage.objects.get(uuid=self.stage.uuid)

    def points(self):
        return queries.list_checkpoints(self.student, self.project.uuid)

    def assert_closed_without_a_point(self, reason):
        self.close()
        assert StageClosure.objects.count() == 1 and self.points() == ()
        event = AuditEvent.objects.get(action="project.closing_checkpoint_skipped")
        assert event.actor_uuid == self.teacher.user_uuid
        assert event.data == {"stage_uuid": str(self.stage.uuid), "reason": reason}


def test_closing_saves_a_point_that_the_student_restores():
    s = Stage()
    with connect_as(db_of(s.env())) as conn:
        conn.execute("CREATE TABLE t AS SELECT 1 AS id")

    s.close()

    (point,) = s.points()
    assert (point.label, point.stage, point.generation) == ("Перед закрытием этапа 3", s.stage.uuid, 1)
    assert s.env().frozen is False
    event = AuditEvent.objects.get(action="project.checkpoint_created")
    assert event.actor_uuid == s.teacher.user_uuid
    moved = commands.restore_checkpoint(s.student, s.project.uuid, point.uuid)
    run_provision(moved, moved.generation)
    with connect_as(db_of(s.env())) as conn:
        assert conn.execute("SELECT id FROM t").fetchall() == [(1,)]


def test_the_point_does_not_take_a_place_of_the_student(monkeypatch):
    s = Stage()
    monkeypatch.setattr(contracts, "CHECKPOINT_LIMIT", 1)
    commands.create_checkpoint(s.student, s.project.uuid, "своя")

    s.close()
    with pytest.raises(Conflict):
        commands.create_checkpoint(s.student, s.project.uuid, "вторая")

    assert len(s.points()) == 2


def test_the_closing_point_leaves_room_for_a_point_of_the_student(monkeypatch):
    s = Stage()
    monkeypatch.setattr(contracts, "CHECKPOINT_LIMIT", 1)
    s.close()

    assert commands.create_checkpoint(s.student, s.project.uuid, "своя").stage is None


def test_a_submitted_stage_is_closed_without_a_point_and_keeps_the_checksum():
    s = Stage()
    sub = commands.submit_stage(s.student, s.project.uuid, s.stage.uuid, "")

    s.close()

    assert s.points() == ()
    assert not AuditEvent.objects.filter(action="project.closing_checkpoint_skipped").exists()
    assert len(sub.checksum) == 64 and sub.checksum == Snapshot.objects.get(uuid=sub.snapshot).checksum


def test_an_open_transaction_does_not_stop_the_closing():
    s = Stage()
    with connect_as(db_of(s.env()), autocommit=False) as conn:
        conn.execute("SELECT 1")
        s.assert_closed_without_a_point("session_open")
        conn.execute("SELECT 1")
    assert s.env().frozen is False


def test_a_missing_or_unready_database_does_not_stop_the_closing():
    Stage(build=False).assert_closed_without_a_point("no_environment")


def test_a_database_in_preparation_does_not_stop_the_closing():
    s = Stage(build=False)
    commands.open_environment(s.student, s.project.uuid, "postgresql")

    s.assert_closed_without_a_point("conflict")


@pytest.mark.parametrize("step", ["snapshot", "unfreeze"])
def test_a_failed_copy_does_not_stop_the_closing(monkeypatch, step):
    s = Stage()

    def broken(*args):
        raise Unavailable("copy failed")

    monkeypatch.setattr(f"modules.environments.commands.{step}", broken)
    s.close()

    assert StageClosure.objects.count() == 1
    # после сбоя разморозки точка уже есть, саму заморозку снимет recover
    assert len(s.points()) == (step == "unfreeze")
    assert (Environment.objects.get().frozen_by is None) == (step == "snapshot")


def test_a_repeat_makes_no_second_point_and_a_foreign_teacher_makes_none():
    s = Stage()
    with pytest.raises(NotFound):
        commands.close_stage(group_teacher(s.offering, 1), s.project.uuid, s.stage.uuid)
    assert ProjectCheckpoint.objects.count() == 0

    first, again = s.close(), s.close()

    assert first == again
    assert ProjectCheckpoint.objects.count() == Snapshot.objects.count() == 1


def test_a_submission_beaten_by_the_closing_is_kept_as_the_closing_point(monkeypatch):
    s = Stage()
    take = env_commands.snapshot

    def closed_meanwhile(*args):
        snap = take(*args)
        monkeypatch.setattr(env_commands, "snapshot", take)
        s.close()
        return snap

    monkeypatch.setattr(env_commands, "snapshot", closed_meanwhile)
    with pytest.raises(Conflict):
        commands.submit_stage(s.student, s.project.uuid, s.stage.uuid, "")

    (point,) = s.points()
    assert (point.stage, point.label) == (s.stage.uuid, "Перед закрытием этапа 3")
    assert StageSubmission.objects.count() == 0 and s.env().frozen is False


@pytest.mark.parametrize("event", ["submission", "closing"])
def test_a_point_is_not_made_when_the_stage_was_settled_before_the_freeze(monkeypatch, event):
    s = Stage()
    freeze = env_commands.freeze

    def late(*args):
        monkeypatch.setattr(env_commands, "freeze", freeze)
        if event == "submission":
            commands.submit_stage(s.student, s.project.uuid, s.stage.uuid, "")
        else:
            StageClosure.objects.create(
                project_id=s.row().pk, stage_id=s.stage_row().pk, actor_uuid=s.teacher.user_uuid
            )
        return freeze(*args)

    monkeypatch.setattr(env_commands, "freeze", late)
    s.close()

    assert s.points() == () and StageClosure.objects.count() == 1
