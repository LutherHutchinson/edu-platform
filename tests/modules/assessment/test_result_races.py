import pytest
from assessment_support import outcomes, published, service, submission_of
from assignment_support import attempt_setup
from concurrency import together

from modules.assessment import commands
from modules.assessment.models import CriterionResult, Grade, GradeRevision

pytestmark = pytest.mark.usefixtures("committed")


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.ASSESSMENT_ENABLED = True


# AC-010-13
def test_two_deliveries_of_the_same_result_make_one_revision():
    env = attempt_setup()
    published(env)
    run = commands.start_run(service(), submission_of(env).uuid)

    results = together(lambda: commands.record_result(service(), run.uuid, outcomes()))

    assert results[0] == results[1]
    assert (Grade.objects.count(), GradeRevision.objects.count(), CriterionResult.objects.count()) == (1, 1, 2)


def test_two_starts_of_a_run_make_one_run():
    env = attempt_setup()
    published(env)
    sub = submission_of(env)

    results = together(lambda: commands.start_run(service(), sub.uuid))

    assert results[0] == results[1]
