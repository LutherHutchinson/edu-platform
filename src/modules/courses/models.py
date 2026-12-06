from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.courses.contracts import (
    Availability,
    CourseRef,
    DeadlineRef,
    JoinRequestRef,
    OfferingRef,
    ReleaseRef,
    TeacherAssignment,
)


class Record(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class CourseDefinition(Record):
    code = models.CharField(max_length=50, unique=True)
    title = models.CharField(max_length=200)

    def to_ref(self):
        return CourseRef(self.uuid, self.code, self.title)


class CourseRelease(Record):
    course = models.ForeignKey(CourseDefinition, on_delete=models.PROTECT, related_name="releases")
    number = models.PositiveIntegerField()
    rules = models.JSONField(default=dict)
    published_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["course", "number"], name="courses_release_number")]

    def to_ref(self):
        return ReleaseRef(self.uuid, self.course.uuid, self.number)


class CourseOffering(Record):
    class Status(models.TextChoices):
        DRAFT = "draft"
        ACTIVE = "active"
        CLOSED = "closed"

    release = models.ForeignKey(CourseRelease, on_delete=models.PROTECT, related_name="offerings")
    title = models.CharField(max_length=200)
    starts_on = models.DateField()
    ends_on = models.DateField()
    status = models.CharField(max_length=16, choices=Status, default=Status.DRAFT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__gte=models.F("starts_on")), name="courses_offering_dates"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "active", "closed"]), name="courses_offering_status"
            ),
        ]

    def to_ref(self):
        groups = tuple(self.groups.order_by("pk").values_list("group_id", flat=True))
        return OfferingRef(
            self.uuid, self.release.uuid, self.title, self.starts_on, self.ends_on, str(self.status), groups
        )


class OfferingGroup(Record):
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="groups")
    # ссылки в чужие модули идут по UUID, их модели не читаются
    group = models.ForeignKey(
        "academic_structure.Group", to_field="uuid", db_column="group_uuid", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=["offering", "group"], name="courses_offering_group")]


class CourseTeacherAssignment(Record):
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="teachers")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="user_uuid", on_delete=models.PROTECT, related_name="+"
    )
    # пусто означает весь поток
    group = models.ForeignKey(
        "academic_structure.Group",
        to_field="uuid",
        db_column="group_uuid",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    ended_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["offering", "user", "group"],
                condition=models.Q(ended_at__isnull=True),
                nulls_distinct=False,
                name="courses_one_active_teacher",
            )
        ]

    def to_assignment(self):
        return TeacherAssignment(self.uuid, self.offering.uuid, self.user_id, self.group_id)


def _user(**kwargs):
    return models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", on_delete=models.PROTECT, related_name="+", **kwargs
    )


class InviteCode(Record):
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="invites")
    group = models.ForeignKey(
        "academic_structure.Group", to_field="uuid", db_column="group_uuid", on_delete=models.PROTECT, related_name="+"
    )
    code_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    max_uses = models.PositiveIntegerField(null=True)
    used_count = models.PositiveIntegerField(default=0)
    disabled_at = models.DateTimeField(null=True)
    created_by = _user(db_column="created_by_uuid")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_uses__isnull=True) | models.Q(used_count__lte=models.F("max_uses")),
                name="courses_invite_uses",
            )
        ]


class JoinRequest(Record):
    class Status(models.TextChoices):
        PENDING = "pending"
        APPROVED = "approved"
        REJECTED = "rejected"

    invite_code = models.ForeignKey(InviteCode, on_delete=models.PROTECT, related_name="requests")
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="requests")
    user = _user(db_column="user_uuid")
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)
    decided_by = _user(db_column="decided_by_uuid", null=True)
    decided_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "offering"], condition=models.Q(status="pending"), name="courses_one_pending_request"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "rejected"]), name="courses_request_status"
            ),
        ]

    def to_ref(self):
        return JoinRequestRef(self.uuid, self.offering.uuid, self.invite_code.group_id, str(self.status))


class Enrollment(Record):
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="enrollments")
    user = _user(db_column="user_uuid")
    status = models.CharField(max_length=16, default="active")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["offering", "user"], name="courses_one_enrollment"),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "withdrawn"]), name="courses_enrollment_status"
            ),
        ]


class AvailabilityRule(Record):
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="availability")
    group = models.ForeignKey(
        "academic_structure.Group", to_field="uuid", db_column="group_uuid", on_delete=models.PROTECT, related_name="+"
    )
    target_type = models.CharField(max_length=32)
    target_uuid = models.UUIDField()
    opens_at = models.DateTimeField()
    closes_at = models.DateTimeField()
    set_by = _user(db_column="set_by_uuid")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["offering", "group", "target_type", "target_uuid"], name="courses_one_availability_rule"
            ),
            models.CheckConstraint(condition=models.Q(closes_at__gt=models.F("opens_at")), name="courses_window_order"),
        ]

    def to_availability(self):
        return Availability(
            self.uuid, self.group_id, self.target_type, self.target_uuid, self.opens_at, self.closes_at, self.version
        )


class Deadline(models.Model):
    """Версия срока задания; только добавляется, действует последняя по номеру."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    offering = models.ForeignKey(CourseOffering, on_delete=models.PROTECT, related_name="deadlines")
    group = models.ForeignKey(
        "academic_structure.Group",
        to_field="uuid",
        db_column="group_uuid",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    enrollment = models.ForeignKey(Enrollment, null=True, on_delete=models.PROTECT, related_name="deadlines")
    # задания появятся в WORK-M1A-010, до этого ссылка только по UUID
    assignment_uuid = models.UUIDField()
    number = models.PositiveIntegerField()
    due_at = models.DateTimeField()
    cutoff_at = models.DateTimeField(null=True)
    reason = models.CharField(max_length=500)
    set_by = _user(db_column="set_by_uuid")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["offering", "group", "assignment_uuid", "number"],
                condition=models.Q(group__isnull=False),
                name="courses_deadline_group_number",
            ),
            models.UniqueConstraint(
                fields=["enrollment", "assignment_uuid", "number"],
                condition=models.Q(enrollment__isnull=False),
                name="courses_deadline_student_number",
            ),
            models.CheckConstraint(
                condition=models.Q(group__isnull=False, enrollment__isnull=True)
                | models.Q(group__isnull=True, enrollment__isnull=False),
                name="courses_deadline_one_scope",
            ),
            models.CheckConstraint(
                condition=models.Q(cutoff_at__isnull=True) | models.Q(cutoff_at__gte=models.F("due_at")),
                name="courses_deadline_cutoff_order",
            ),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="courses_deadline_number"),
        ]

    def to_ref(self):
        scope = "group" if self.group_id else "student"
        return DeadlineRef(self.uuid, self.number, self.assignment_uuid, scope, self.due_at, self.cutoff_at)
