from modules.audit.contracts import USER
from modules.audit.exceptions import Forbidden
from modules.audit.models import AuditEvent


def events_for(actor, object):
    """События объекта по возрастанию времени записи: admin с MFA или владелец учётной записи."""
    if not _may_read(actor, object):
        raise Forbidden("audit events are not visible")
    events = AuditEvent.objects.filter(object_type=object.type, object_uuid=object.uuid).order_by("id")
    return tuple(event.to_record() for event in events)


# TODO: область преподавателя проверит workflow, пока ему отказ
def _may_read(actor, obj):
    if actor.has_role("admin") and actor.mfa_passed:
        return True
    return obj.type == USER and actor.user_uuid is not None and obj.uuid == actor.user_uuid
