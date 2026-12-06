from uuid import uuid4

from django.conf import settings
from django.db import models

from modules.academic_structure.contracts import GroupRef, Membership, TransferRecord


class Record(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class Group(Record):
    code = models.CharField(max_length=50, unique=True)
    title = models.CharField(max_length=200)
    admission_year = models.PositiveSmallIntegerField()
    closed_at = models.DateTimeField(null=True)

    def to_ref(self):
        return GroupRef(self.uuid, self.code, self.title, self.admission_year)


class GroupMembership(Record):
    group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name="memberships")
    # ссылка по UUID, чтобы не читать чужую модель ради внутреннего id
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="user_uuid", on_delete=models.PROTECT, related_name="+"
    )
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=models.Q(ended_at__isnull=True), name="academic_one_active_membership"
            )
        ]

    def to_membership(self):
        return Membership(self.uuid, self.user_id, self.group.uuid, self.version)


class StudentTransfer(models.Model):
    """Неизменяемая запись: приложению выданы только SELECT и INSERT."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, to_field="uuid", db_column="user_uuid", on_delete=models.PROTECT, related_name="+"
    )
    from_group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name="+")
    to_group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=500)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        to_field="uuid",
        db_column="performed_by_uuid",
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~models.Q(from_group=models.F("to_group")), name="academic_transfer_moves")
        ]

    def to_record(self):
        return TransferRecord(
            self.uuid,
            self.user_id,
            self.from_group.uuid,
            self.to_group.uuid,
            self.reason,
            self.performed_by_id,
            self.created_at,
        )
