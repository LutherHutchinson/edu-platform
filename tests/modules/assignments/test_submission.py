import pytest
from assignment_support import attempt_setup
from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.utils import timezone

from modules.assignments import commands
from modules.assignments.models import Attempt, Submission, SubmissionArtifact

pytestmark = pytest.mark.django_db


def make_attempt():
    env = attempt_setup()
    ref = commands.start_attempt(env.student, env.offering.uuid, env.assignment.uuid)
    return Attempt.objects.get(uuid=ref.uuid)


def make_submission(attempt, key="key-1"):
    return Submission.objects.create(
        attempt=attempt,
        idempotency_key=key,
        payload_hash="a" * 64,
        accepted_at=timezone.now(),
        engine="postgresql",
        engine_version="18",
        manifest={"artifacts": []},
        deadline=None,
        due_at=None,
        cutoff_at=None,
        late_policy=None,
        is_late=False,
    )


# F-SUB-02, AC-009-08
def test_one_submission_per_attempt_and_the_key_is_unique_within_it():
    attempt = make_attempt()
    make_submission(attempt)

    with pytest.raises(IntegrityError), transaction.atomic():
        make_submission(attempt, key="key-2")


def test_artifact_kind_is_code_file_or_db_snapshot():
    sub = make_submission(make_attempt())
    for kind in ("code", "file", "db_snapshot"):
        SubmissionArtifact.objects.create(submission=sub, kind=kind, manifest_entry={"kind": kind})

    with pytest.raises(IntegrityError), transaction.atomic():
        SubmissionArtifact.objects.create(submission=sub, kind="other", manifest_entry={})


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE assignments_submission SET is_late = true",
        "DELETE FROM assignments_submission",
        "UPDATE assignments_submissionartifact SET kind = 'file'",
        "DELETE FROM assignments_submissionartifact",
    ],
)
def test_nobody_changes_or_deletes_a_submission_even_the_owner_role(statement):
    sub = make_submission(make_attempt())
    SubmissionArtifact.objects.create(submission=sub, kind="code", manifest_entry={})

    with pytest.raises(Exception, match="submission is immutable"), transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(statement)


def test_application_role_appends_submissions_but_never_changes_or_deletes_them():
    attempt = make_attempt()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    sub = make_submission(attempt)
    SubmissionArtifact.objects.create(submission=sub, kind="code", manifest_entry={})

    assert Submission.objects.filter(attempt_id=attempt.pk).count() == 1
    for statement in (
        "UPDATE assignments_submission SET is_late = true",
        "UPDATE assignments_submissionartifact SET kind = 'file'",
        "DELETE FROM assignments_submission",
        "DELETE FROM assignments_submissionartifact",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)


def test_application_role_moves_the_attempt_through_the_submit_states_only():
    attempt = make_attempt()
    with connection.cursor() as cur:
        cur.execute("SET LOCAL ROLE edu_app")

    updated = Attempt.objects.filter(pk=attempt.pk).update(
        status="submitting", submit_key="k", submit_content_hash="b" * 64, submit_accepted_at=timezone.now()
    )

    assert updated == 1
    for statement in (
        "UPDATE assignments_attempt SET number = 9",
        "UPDATE assignments_attempt SET user_uuid = gen_random_uuid()",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(statement)
