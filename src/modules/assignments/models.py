from uuid import uuid4

from django.db import models

from modules.assignments.contracts import KINDS, AssignmentRef, SeriesRef, VersionRef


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
