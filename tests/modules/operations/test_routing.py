import pytest
from people import actor

from modules.operations import commands
from modules.operations.dispatch import queue_of

pytestmark = pytest.mark.django_db

HASH = "a" * 64


def begun(kind):
    return commands.begin(actor(), kind, "k", HASH).uuid


def test_assessment_check_goes_to_its_own_queue():
    assert queue_of(begun("assessment.check")) == "assessment"


@pytest.mark.parametrize("kind", ["environments.provision", "environments.drop", "assignments.submit"])
def test_other_kinds_stay_in_default_queue(kind):
    assert queue_of(begun(kind)) is None
