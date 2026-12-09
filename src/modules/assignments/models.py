from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.assignments.contracts import (
    ARTIFACT_KINDS,
    IN_PROGRESS,
    KINDS,
    LATE_MODES,
    SUBMITTED,
    SUBMITTING,
    UNFINISHED,
    AnswerRef,
    ArtifactRef,
    AssignmentRef,
    AttemptRef,
    LatePolicyRef,
    SeriesRef,
    SubmissionRef,
    VersionRef,
)


def _course():
    return models.ForeignKey(
        "courses.CourseDefinition",
        to_field="uuid",
        db_column="course_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )


class AssignmentSeries(models.Model):
    """Задания серии делят одну среду студента."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    course = _course()
    title = models.CharField(max_length=200)

    def to_ref(self):
        return SeriesRef(self.uuid, self.course_id, self.title)


class Assignment(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    course = _course()
    series = models.ForeignKey(AssignmentSeries, null=True, on_delete=models.PROTECT, related_name="assignments")
    series_position = models.PositiveIntegerField(null=True)
    slug = models.CharField(max_length=63)
    kind = models.CharField(max_length=16)
    current_version = models.PositiveIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["course", "slug"], name="assignments_slug_unique"),
            models.UniqueConstraint(
                fields=["series", "series_position"],
                condition=models.Q(series__isnull=False),
                name="assignments_series_position_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(series__isnull=True, series_position__isnull=True)
                | models.Q(series__isnull=False, series_position__gte=1),
                name="assignments_series_with_position",
            ),
            models.CheckConstraint(condition=models.Q(kind__in=KINDS), name="assignments_kind_known"),
        ]

    def to_ref(self):
        series = self.series.uuid if self.series_id else None
        return AssignmentRef(
            self.uuid, self.course_id, series, self.series_position, self.slug, self.kind, self.current_version
        )


class AssignmentVersion(models.Model):
    """Неизменяема после публикации."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    statement = models.TextField()
    engine = models.CharField(max_length=32)
    engine_version = models.CharField(max_length=32)
    environment_template = models.ForeignKey(
        "environments.EnvironmentTemplate",
        to_field="uuid",
        db_column="template_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )
    max_score = models.DecimalField(max_digits=7, decimal_places=2)
    max_attempts = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["assignment", "number"], name="assignments_version_unique"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="assignments_version_number"),
            models.CheckConstraint(condition=models.Q(max_score__gt=0), name="assignments_max_score"),
            models.CheckConstraint(condition=models.Q(max_attempts__gte=1), name="assignments_max_attempts"),
        ]

    def to_ref(self):
        return VersionRef(
            self.uuid,
            self.assignment.uuid,
            self.number,
            self.engine,
            self.engine_version,
            self.max_score,
            self.max_attempts,
        )


class LatePolicyVersion(models.Model):
    """Политика опоздания потока для задания; параметры заполнены строго по режиму."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    offering = models.ForeignKey(
        "courses.CourseOffering",
        to_field="uuid",
        db_column="offering_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )
    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="late_policies")
    number = models.PositiveIntegerField()
    mode = models.CharField(max_length=16)
    percent_per_day = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    max_penalty = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    cap_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        to_field="uuid",
        db_column="set_by_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["offering", "assignment", "number"], name="assignments_policy_unique"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="assignments_policy_number"),
            models.CheckConstraint(condition=models.Q(mode__in=LATE_MODES), name="assignments_policy_mode"),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        mode="deduction",
                        percent_per_day__gte=0,
                        percent_per_day__lte=100,
                        percent_per_day__isnull=False,
                        max_penalty__isnull=False,
                        max_penalty__gte=0,
                        max_penalty__lte=100,
                        cap_percent__isnull=True,
                    )
                    | models.Q(
                        mode="cap",
                        cap_percent__gte=0,
                        cap_percent__lte=100,
                        cap_percent__isnull=False,
                        percent_per_day__isnull=True,
                        max_penalty__isnull=True,
                    )
                    | models.Q(
                        mode="manual",
                        percent_per_day__isnull=True,
                        max_penalty__isnull=True,
                        cap_percent__isnull=True,
                    )
                ),
                name="assignments_policy_params",
            ),
        ]

    def to_ref(self):
        return LatePolicyRef(
            self.uuid,
            self.offering_id,
            self.assignment.uuid,
            self.number,
            self.mode,
            self.percent_per_day,
            self.max_penalty,
            self.cap_percent,
        )


class Attempt(models.Model):
    """Попытка студента в потоке; привязана к пользователю и потоку, а не к Enrollment."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="user_uuid", on_delete=models.PROTECT, related_name="+"
    )
    offering = models.ForeignKey(
        "courses.CourseOffering",
        to_field="uuid",
        db_column="offering_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )
    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="attempts")
    assignment_version = models.ForeignKey(AssignmentVersion, on_delete=models.PROTECT, related_name="attempts")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=16, default=IN_PROGRESS)
    environment = models.ForeignKey(
        "environments.Environment",
        to_field="uuid",
        db_column="environment_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )
    submit_accepted_at = models.DateTimeField(null=True)
    submit_content_hash = models.CharField(max_length=64, blank=True)
    submit_operation = models.UUIDField(null=True)
    submit_key = models.CharField(max_length=100, blank=True)
    # срок и политика на момент приёма запроса; опоздание считается по ним, а не по состоянию на фиксацию
    submit_terms = models.JSONField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "offering", "assignment", "number"], name="assignments_attempt_number"
            ),
            models.UniqueConstraint(
                fields=["user", "offering", "assignment"],
                condition=models.Q(status__in=UNFINISHED),
                name="assignments_attempt_one_unfinished",
            ),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="assignments_attempt_number_positive"),
            models.CheckConstraint(
                condition=models.Q(status__in=(IN_PROGRESS, SUBMITTING, SUBMITTED)), name="assignments_attempt_status"
            ),
        ]

    def to_ref(self):
        return AttemptRef(
            self.uuid,
            self.assignment.uuid,
            self.assignment_version.number,
            self.number,
            self.status,
            self.environment_id,
        )


class AttemptAnswer(models.Model):
    """Последний черновик слота; история не хранится."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    attempt = models.ForeignKey(Attempt, on_delete=models.PROTECT, related_name="answers")
    slot = models.CharField(max_length=64)
    content = models.TextField()
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["attempt", "slot"], name="assignments_answer_slot"),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="assignments_answer_revision"),
        ]

    def to_ref(self):
        return AnswerRef(self.attempt.uuid, self.slot, self.revision)


class Submission(models.Model):
    """Принятая отправка; неизменяема, одна на попытку."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, related_name="submission")
    idempotency_key = models.CharField(max_length=100)
    payload_hash = models.CharField(max_length=64)
    accepted_at = models.DateTimeField()
    # зачисление на момент приёма; пусто только у записей до WORK-M1A-003
    enrollment = models.UUIDField(null=True)
    engine = models.CharField(max_length=50)
    engine_version = models.CharField(max_length=50)
    manifest = models.JSONField()
    deadline = models.UUIDField(null=True)
    due_at = models.DateTimeField(null=True)
    cutoff_at = models.DateTimeField(null=True)
    late_policy = models.ForeignKey(LatePolicyVersion, null=True, on_delete=models.PROTECT, related_name="+")
    is_late = models.BooleanField()

    def to_ref(self):
        arts = tuple(ArtifactRef(a.kind, a.manifest_entry) for a in self.artifacts.order_by("id"))
        return SubmissionRef(
            self.uuid,
            self.attempt.uuid,
            self.accepted_at,
            self.is_late,
            self.due_at,
            self.cutoff_at,
            self.engine,
            self.engine_version,
            arts,
        )


class SubmissionArtifact(models.Model):
    """Артефакт отправки: код, файл или снимок базы; неизменяем."""

    created_at = models.DateTimeField(auto_now_add=True)
    submission = models.ForeignKey(Submission, on_delete=models.PROTECT, related_name="artifacts")
    kind = models.CharField(max_length=16)
    manifest_entry = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(kind__in=ARTIFACT_KINDS), name="assignments_artifact_kind"),
        ]
