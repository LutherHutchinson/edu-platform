from uuid import uuid4

from modules.identity import commands
from modules.identity.models import User
from shared.actor import ActorContext, Role


def actor(*roles, mfa=True, user=None):
    return ActorContext(
        user_uuid=user or uuid4(),
        correlation_id=uuid4(),
        roles=tuple(Role(name) for name in roles),
        mfa_passed=mfa,
    )


def guest():
    return ActorContext(user_uuid=None, correlation_id=uuid4(), client_addr=str(uuid4()))


def make_user(name="Тестовый Пользователь"):
    address = f"{uuid4().hex[:12]}@example.test"
    commands.register(guest(), address, "korova-na-lugu-42", name)
    return User.objects.get(email=address)
