from uuid import uuid4

from django.db import models
from django.db.models import Q

from modules.content_management.contracts import ReleaseRef


class ContentRelease(models.Model):
    """Неизменяемый снимок опубликованного пакета; переключается только признак active."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    course_uuid = models.UUIDField()
    number = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    author_uuid = models.UUIDField()
    items = models.JSONField()
    active = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["course_uuid", "sha256"], name="content_release_package_once"),
            models.UniqueConstraint(fields=["course_uuid", "number"], name="content_release_number_once"),
            models.UniqueConstraint(
                fields=["course_uuid"], condition=Q(active=True), name="content_release_one_active"
            ),
        ]

    def to_ref(self):
        return ReleaseRef(self.uuid, self.course_uuid, self.number, self.sha256, self.active)
