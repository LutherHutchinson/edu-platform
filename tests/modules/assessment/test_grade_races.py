from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from itertools import count
from threading import Event

import pytest
from assessment_support import graded, outcomes, published, service, submission_of
from assignment_support import attempt_setup
from concurrency import together
from django.db import connection

from modules.assessment import commands
from modules.assessment.exceptions import Conflict, VersionConflict
from modules.assessment.models import Grade, GradeRevision

pytestmark = pytest.mark.usefixtures("committed")


# AC-010-14
def test_two_teachers_correcting_the_same_revision_get_one_revision_and_one_conflict():
    env = attempt_setup()
    _, grade = graded(env)

    def attempt():
        try:
            return commands.revise_grade(env.teacher, grade.uuid, D("9"), "проверено вручную", 1)
        except VersionConflict as err:
            return err

    results = together(attempt)

    assert sorted(type(r).__name__ for r in results) == ["GradeRef", "VersionConflict"]
    assert GradeRevision.objects.filter(grade=grade).count() == 2


def test_two_teachers_giving_the_first_grade_get_one_grade_and_one_conflict():
    env = attempt_setup()
    sub = submission_of(env)

    def attempt():
        try:
            return commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")
        except VersionConflict as err:
            return err

    results = together(attempt)

    assert sorted(type(r).__name__ for r in results) == ["GradeRef", "VersionConflict"]
    assert GradeRevision.objects.count() == 1


@pytest.mark.parametrize("round_", range(5))
def test_a_manual_grade_racing_with_an_automatic_result_stays_current_if_it_was_accepted(round_, settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    sub = submission_of(env)
    published(env)
    first = commands.start_run(service(), sub.uuid)
    commands.record_failure(service(), first.uuid, "runner_unavailable")
    turn = count()

    def attempt():
        if next(turn):
            run = commands.start_run(env.teacher, sub.uuid)
            commands.record_result(service(), run.uuid, outcomes())
            return "auto"
        try:
            commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")
        except Conflict:
            return "refused"
        return "manual"

    results = together(attempt)

    grade = Grade.objects.get(submission=sub.uuid)
    current = grade.revisions.get(number=grade.current_revision)
    assert current.source == ("manual" if "manual" in results else "auto")


def side_by_side(first, second):
    """second стартует, когда first позовёт pause, и не должен закончиться, пока first стоит."""
    inside, done = Event(), Event()

    def pause():
        inside.set()
        assert not done.wait(2), "the second command did not wait for the first one"

    def one():
        try:
            return first(pause)
        finally:
            connection.close()

    def two():
        try:
            assert inside.wait(10)
            return second()
        except Conflict as err:
            return err
        finally:
            done.set()
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(one), pool.submit(two)
        return a.result(), b.result()


def ready_to_check(settings):
    settings.ASSESSMENT_ENABLED = True
    env = attempt_setup()
    sub = submission_of(env)
    published(env)
    return env, sub


def test_a_check_does_not_start_in_the_middle_of_manual_grading(monkeypatch, settings):
    env, sub = ready_to_check(settings)
    grade_of = commands._grade_of

    def grading(pause):
        def paused(*args):
            pause()
            return grade_of(*args)

        monkeypatch.setattr(commands, "_grade_of", paused)
        return commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")

    grade, run = side_by_side(grading, lambda: commands.start_run(service(), sub.uuid))

    assert (grade.source, run.status) == ("manual", "queued")


def test_manual_grading_waits_for_a_starting_check_and_is_refused(monkeypatch, settings):
    env, sub = ready_to_check(settings)
    record = commands.audit.record

    def starting(pause):
        def paused(actor, action, *args):
            if action == "assessment.run_started":
                pause()
            return record(actor, action, *args)

        monkeypatch.setattr(commands.audit, "record", paused)
        return commands.start_run(service(), sub.uuid)

    run, refused = side_by_side(
        starting, lambda: commands.grade_manually(env.teacher, sub.uuid, D("9"), "проверено вручную")
    )

    assert run.status == "queued" and isinstance(refused, Conflict)
    assert not Grade.objects.exists()
