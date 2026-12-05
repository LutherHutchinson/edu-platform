import json
from uuid import UUID

from django.db import transaction

from modules.audit.exceptions import ValidationError
from modules.audit.models import AuditEvent
from modules.audit.validation import check_data, check_text


def record(actor, action, object, reason, data):
    """Пишет событие в транзакции вызывающего; права на само действие проверяет он же."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("audit.record requires an open transaction")
    check_text("action", action, 100)
    check_text("object type", object.type, 50)
    if not isinstance(object.uuid, UUID):
        raise ValidationError("object uuid is required")
    check_text("reason", reason)
    if not isinstance(data, dict):
        raise ValidationError("data must be a dict")
    check_data(data)
    event = AuditEvent.objects.create(
        actor_uuid=actor.user_uuid,
        action=action,
        object_type=object.type,
        object_uuid=object.uuid,
        reason=reason,
        data=json.loads(json.dumps(data)),
    )
    return event.to_record()
