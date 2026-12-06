from uuid import uuid4

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower

from modules.identity.contracts import ROLES


class Record(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class MutableRecord(Record):
    updated_at = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class User(AbstractBaseUser, MutableRecord):
    class Status(models.TextChoices):
        ACTIVE = "active"
        BLOCKED = "blocked"

    email = models.CharField(max_length=254, unique=True)
    password = models.CharField(max_length=128, db_column="password_hash")
    full_name = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    is_staff_account = models.BooleanField(default=False)
    session_epoch = models.PositiveIntegerField(default=1)
    last_login = None

    objects = BaseUserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("email"), name="identity_user_email_ci"),
            models.CheckConstraint(condition=models.Q(status__in=["active", "blocked"]), name="identity_user_status"),
        ]

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE


class RoleAssignment(MutableRecord):
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="roles")
    role = models.CharField(max_length=32)
    scope_type = models.CharField(max_length=50, null=True)
    scope_uuid = models.UUIDField(null=True)
    granted_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, related_name="+")
    revoked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "role", "scope_type", "scope_uuid"],
                condition=models.Q(revoked_at__isnull=True),
                nulls_distinct=False,
                name="identity_one_active_role",
            ),
            models.CheckConstraint(condition=models.Q(role__in=ROLES), name="identity_role_name"),
        ]


class TotpDevice(MutableRecord):
    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name="totp")
    secret_encrypted = models.TextField()
    confirmed_at = models.DateTimeField(null=True)
    last_used_step = models.BigIntegerField(null=True)


class LoginThrottle(Record):
    key = models.CharField(max_length=64)
    window_started_at = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "window_started_at"], name="identity_throttle_window")]


class PasswordResetToken(Record):
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="resets")
    token_hash = models.CharField(max_length=64, unique=True)
    issued_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
