import pytest
from assignment_support import attempt_setup
from concurrency import together

from modules.assignments import commands
from modules.assignments.exceptions import VersionConflict
from modules.assignments.models import Attempt, AttemptAnswer
from modules.environments.models import Environment

pytestmark = pytest.mark.usefixtures("committed")


# F-ASG-15
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_starts_make_one_attempt_and_one_environment(round_):
    env = attempt_setup()

    refs = together(lambda: commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid), 2)

    assert refs[0] == refs[1]
    assert Attempt.objects.count() == 1
    assert Environment.objects.count() == 1


# F-ASG-23
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_writes_apply_once(round_):
    env = attempt_setup()
    attempt = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    commands.save_answer(env.student, attempt.uuid, "main", "v1", None)

    def write():
        try:
            return commands.save_answer(env.student, attempt.uuid, "main", "v2", 1)
        except VersionConflict:
            return None

    results = together(write, 2)

    assert sorted(r is None for r in results) == [False, True]
    assert AttemptAnswer.objects.get().revision == 2


@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_first_writes_apply_once(round_):
    env = attempt_setup()
    attempt = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)

    def write():
        try:
            return commands.save_answer(env.student, attempt.uuid, "main", "v", None)
        except VersionConflict:
            return None

    results = together(write, 2)

    assert sorted(r is None for r in results) == [False, True]
    assert AttemptAnswer.objects.count() == 1


@pytest.mark.parametrize("round_", range(3))
def test_simultaneous_starts_after_a_submitted_attempt_make_one_new_attempt(round_):
    env = attempt_setup(max_attempts=3)
    first = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    Attempt.objects.filter(uuid=first.uuid).update(status="submitted")

    refs = together(lambda: commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid), 2)

    assert refs[0] == refs[1]
    assert refs[0].number == 2
    assert Attempt.objects.count() == 2
