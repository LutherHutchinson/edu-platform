from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.courses.contracts import CourseRef, OfferingRef, ReleaseRef, TeacherAssignment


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
