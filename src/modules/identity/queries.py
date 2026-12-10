import time
from uuid import UUID, uuid4

from django.conf import settings

from modules.identity.contracts import UserCard
from modules.identity.exceptions import Forbidden, NotFound, Unauthenticated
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


def own_name(actor):
    """Имя вошедшего пользователя для шапки и меню."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    return User.objects.values_list("full_name", flat=True).get(uuid=actor.user_uuid)


def own_email(actor):
    """Почта вошедшего пользователя для меню аккаунта."""
    if actor.user_uuid is None:
        raise Forbidden("sign in first")
    return User.objects.values_list("email", flat=True).get(uuid=actor.user_uuid)


def find_user(actor, email):
    if not (actor.is_admin and actor.mfa_passed):
        raise Forbidden("admin with MFA is required")
    email = email.strip().lower() if isinstance(email, str) and "\x00" not in email else ""
    user = User.objects.filter(email=email).first()
    if user is None:
        raise NotFound("user not found")
    return user.uuid


def find_account(actor, email):
    """UUID по email для workflow сброса пароля; область преподавателя проверяет он."""
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("teacher"))):
        raise Forbidden("teacher or admin with MFA is required")
    email = email.strip().lower() if isinstance(email, str) and "\x00" not in email else ""
    user = User.objects.filter(email=email).first()
    if user is None:
        raise NotFound("user not found")
    return user.uuid


def get_users(actor, users):
    """Карточки по UUID, неизвестные пропускаются; область преподавателя проверяет вызывающий."""
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("teacher"))):
        raise Forbidden("teacher or admin with MFA is required")
    found = User.objects.filter(uuid__in=users).order_by("pk")
    return tuple(UserCard(u.uuid, u.email, u.full_name) for u in found)


def _past_limit(session):
    return session.get("authenticated_at", 0) + settings.STAFF_SESSION_LIMIT - time.time() < 1
