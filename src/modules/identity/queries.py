import time
from uuid import UUID, uuid4

from django.conf import settings

from modules.identity.exceptions import Unauthenticated
from modules.identity.models import User
from shared.actor import ActorContext, Role


def get_actor(session):
    """Контекст из сессии; статус, эпоха и роли перечитываются из БД на каждом запросе."""
    try:
        user_uuid = UUID(session["user_uuid"])
        epoch = session["session_epoch"]
    except (KeyError, ValueError) as err:
        raise Unauthenticated("no session") from err
    # middleware закрывает такую сессию только на ответе, view не должен успеть её обслужить
    if session.get("mfa_passed") and _past_limit(session):
        raise Unauthenticated("session is no longer valid")
    user = User.objects.filter(uuid=user_uuid, session_epoch=epoch, status=User.Status.ACTIVE).first()
    if user is None:
        raise Unauthenticated("session is no longer valid")
    roles = tuple(Role(r.role, r.scope_type, r.scope_uuid) for r in user.roles.filter(revoked_at=None).order_by("pk"))
    return ActorContext(
        user_uuid=user.uuid,
        correlation_id=uuid4(),
        roles=roles,
        session_epoch=user.session_epoch,
        mfa_passed=bool(session.get("mfa_passed")),
    )


def _past_limit(session):
    return session.get("authenticated_at", 0) + settings.STAFF_SESSION_LIMIT - time.time() < 1
