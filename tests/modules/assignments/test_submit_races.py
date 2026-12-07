from uuid import uuid4

import pytest
from assignment_support import attempt_setup
from concurrency import together

from modules.assignments import commands
from modules.assignments.exceptions import Conflict
from modules.assignments.models import Attempt
from modules.operations.models import Operation

pytestmark = pytest.mark.usefixtures("committed")


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SUBMIT_WITH_DB_ENABLED = True


def ready():
    env = attempt_setup()
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    commands.save_answer(env.student, ref.uuid, "main", "SELECT 1", None)
    return env, ref


# F-SUB-05, AC-009-13
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_requests_with_one_key_make_one_operation(round_):
    env, ref = ready()

    ops = together(lambda: commands.accept_submit(env.student, ref.uuid, 1, "same-key"), 2)

    assert ops[0] == ops[1]
    assert Operation.objects.filter(kind="assignments.submit").count() == 1
    assert Attempt.objects.get(uuid=ref.uuid).status == "submitting"


# F-SUB-05, AC-009-14
@pytest.mark.parametrize("round_", range(3))
def test_two_simultaneous_requests_with_different_keys_make_one_operation_and_one_conflict(round_):
    env, ref = ready()

    def accept():
        try:
            return commands.accept_submit(env.student, ref.uuid, 1, uuid4().hex)
        except Conflict as err:
            return err

    results = together(accept, 2)

    assert sorted(isinstance(r, Conflict) for r in results) == [False, True]
    assert Operation.objects.filter(kind="assignments.submit").count() == 1
