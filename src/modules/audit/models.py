from types import MappingProxyType
from uuid import uuid4

from django.db import models
from django.db.models.functions import Now

from modules.audit.contracts import AuditRecord, ObjectRef


class AuditEvent(models.Model):
    uuid = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(db_default=Now())
    actor_uuid = models.UUIDField(null=True)
    action = models.CharField(max_length=100)
    object_type = models.CharField(max_length=50)
    object_uuid = models.UUIDField()
    reason = models.TextField()
    data = models.JSONField()
    occurred_at = models.DateTimeField(db_default=Now())

    class Meta:
        indexes = [models.Index(fields=["object_type", "object_uuid"], name="audit_object_idx")]

    def to_record(self):
        return AuditRecord(
            uuid=self.uuid,
            actor_uuid=self.actor_uuid,
            action=self.action,
            object=ObjectRef(self.object_type, self.object_uuid),
            reason=self.reason,
            data=MappingProxyType(self.data),
            occurred_at=self.occurred_at,
        )
