from uuid import uuid4

from django.db import models

from modules.assessment.contracts import (
    AUTO,
    MANUAL,
    QUEUED,
    RUN_STATUSES,
    SOURCES,
    TECHNICAL_FAILURE,
    CriteriaRef,
    CriterionRef,
    GradeRef,
    RunRef,
)

# ссылки на другие модули хранятся как uuid без внешних ключей, целостность держат команды


def _in(field, values):
    return models.Q(**{f"{field}__in": values})


class CriteriaVersion(models.Model):
    """Неизменяема; одна на версию задания."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    assignment_version = models.UUIDField(unique=True)
    criteria = models.JSONField()
    comparison_options = models.JSONField()
    checksum = models.CharField(max_length=64)

    def to_ref(self):
        items = tuple(
            CriterionRef(c["key"], models.DecimalField().to_python(c["weight"]), c["title"]) for c in self.criteria
        )
        return CriteriaRef(self.uuid, self.assignment_version, self.checksum, self.comparison_options, items)


class TestSet(models.Model):
    """Скрытые запросы и эталон; наружу из модуля не отдаются."""

    __test__ = False

    created_at = models.DateTimeField(auto_now_add=True)
    criteria_version = models.OneToOneField(CriteriaVersion, on_delete=models.PROTECT, related_name="test_set")
    manifest = models.JSONField()


class AssessmentRun(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submission = models.UUIDField()
    number = models.PositiveIntegerField()
    criteria_version = models.ForeignKey(CriteriaVersion, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, default=QUEUED)
    execution_job = models.UUIDField(null=True)
    failure_kind = models.CharField(max_length=50, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["submission", "number"], name="assessment_run_number"),
            models.CheckConstraint(condition=_in("status", RUN_STATUSES), name="assessment_run_status"),
            models.CheckConstraint(
                condition=models.Q(status=TECHNICAL_FAILURE, failure_kind__gt="")
                | ~models.Q(status=TECHNICAL_FAILURE) & models.Q(failure_kind=""),
                name="assessment_run_failure_kind",
            ),
        ]

    def to_ref(self):
        return RunRef(self.uuid, self.submission, self.number, self.status, self.criteria_version.uuid)


class CriterionResult(models.Model):
    """Только добавляется; запроса и эталона здесь нет."""

    run = models.ForeignKey(AssessmentRun, on_delete=models.PROTECT, related_name="results")
    criterion_key = models.CharField(max_length=64)
    passed = models.BooleanField()
    timed_out = models.BooleanField(default=False)
    score = models.DecimalField(max_digits=9, decimal_places=6)
    public_message = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "criterion_key"], name="assessment_result_key")]


class Grade(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    submission = models.UUIDField(unique=True)
    enrollment = models.UUIDField(db_index=True)
    assignment = models.UUIDField()
    current_revision = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [models.Index(fields=["enrollment", "assignment"])]


class GradeRevision(models.Model):
    """Только добавляется: прежняя ревизия остаётся."""

    created_at = models.DateTimeField(auto_now_add=True)
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    source = models.CharField(max_length=8)
    run = models.UUIDField(null=True)
    # сырой балл хранится с шестью знаками: итог считается по неокруглённому значению
    raw_score = models.DecimalField(max_digits=9, decimal_places=6)
    penalty_percent = models.DecimalField(max_digits=12, decimal_places=6)
    final_score = models.DecimalField(max_digits=7, decimal_places=2)
    reason = models.TextField(blank=True)
    author = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["grade", "number"], name="assessment_revision_number"),
            models.UniqueConstraint(
                fields=["run"], condition=models.Q(run__isnull=False), name="assessment_revision_run"
            ),
            models.CheckConstraint(condition=_in("source", SOURCES), name="assessment_revision_source"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="assessment_revision_number_positive"),
            models.CheckConstraint(
                condition=models.Q(source=AUTO, run__isnull=False)
                | models.Q(source=MANUAL, author__isnull=False) & ~models.Q(reason=""),
                name="assessment_revision_source_fields",
            ),
            models.CheckConstraint(
                condition=models.Q(raw_score__gte=0, final_score__gte=0, penalty_percent__gte=0),
                name="assessment_revision_scores_not_negative",
            ),
        ]

    def to_grade_ref(self):
        return GradeRef(
            self.grade.uuid,
            self.grade.submission,
            self.number,
            self.source,
            self.raw_score,
            self.penalty_percent,
            self.final_score,
        )
