from uuid import uuid4

from django.db import models

from modules.storage.contracts import FileRef, UploadRef


class FileVersion(models.Model):
    """Неизменяема; владелец и ключ на диске наружу не отдаются."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    owner_id = models.UUIDField()
    name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    key = models.CharField(max_length=64, unique=True)

    def to_ref(self):
        return FileRef(self.uuid, self.name, self.content_type, self.size, self.sha256)


class UploadSession(models.Model):
    """Незавершённая загрузка; после завершения ссылается на свою версию."""

    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    owner_id = models.UUIDField()
    name = models.CharField(max_length=200)
    size = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField()
    version = models.OneToOneField(FileVersion, null=True, on_delete=models.PROTECT, related_name="upload")

    def to_ref(self):
        return UploadRef(self.uuid, self.name, self.size, self.expires_at)
