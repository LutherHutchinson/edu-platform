from datetime import timedelta

from django.conf import settings
from django.db.models.functions import Now
from django.utils import timezone

from modules.execution.contracts import CLOSED, EXPIRED, LOST, OPEN, SessionRef
from modules.execution.exceptions import NotFound
from modules.execution.jobs import as_uuid
from modules.execution.models import SQLSession


def expiry():
    return timezone.now() + timedelta(seconds=settings.EXECUTION["session_ttl"])


def own(actor, session):
    """Сессия автора; чужая и неизвестная дают один отказ."""
    found = SQLSession.objects.filter(uuid=as_uuid(session), actor_id=actor.user_uuid).first()
    if found is None:
        raise NotFound("session is not available")
    return found


def set_status(sess, status):
    """Только из open: итог, уже записанный другим вызовом, не перезаписывается."""
    SQLSession.objects.filter(pk=sess.pk, status=OPEN).update(status=status, updated_at=Now())


def touch(sess):
    SQLSession.objects.filter(pk=sess.pk, status=OPEN).update(expires_at=expiry(), updated_at=Now())


def ref(sess):
    sess.refresh_from_db()
    return SessionRef(sess.uuid, sess.status)


def final(status):
    return status if status in (CLOSED, EXPIRED, LOST) else LOST
