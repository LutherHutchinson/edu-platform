from django.test import Client

from modules.identity.contracts import SessionData
from modules.identity.models import RoleAssignment, User


def signed_in(actor=None, mfa=None, **kwargs):
    client = Client(HTTP_HOST="localhost", **kwargs)
    if actor is None:
        return client
    user = User.objects.get(uuid=actor.user_uuid)
    # веб-слой берёт роли из БД, а не из тестового контекста
    for role in actor.roles:
        RoleAssignment.objects.get_or_create(user=user, role=role.name, revoked_at=None)
    client.force_login(user)
    session = client.session
    session.update(SessionData(user.uuid, user.session_epoch, actor.mfa_passed if mfa is None else mfa).to_session())
    session.save()
    # после force_login у клиента остаётся cookie первой сессии
    client.cookies["sessionid"] = session.session_key
    return client


def get(client, path):
    return client.get(path, secure=True)


def post(client, path, data=None):
    return client.post(path, data or {}, secure=True)
