import time
from uuid import uuid4

import pyotp

from modules.identity import commands
from modules.identity.models import TotpDevice, User
from shared.actor import ActorContext, Role

PASSWORD = "korova-na-lugu-42"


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
    commands.register(guest(), address, PASSWORD, name)
    return User.objects.get(email=address)


def code(secret):
    return pyotp.TOTP(secret).at(time.time())


def make_admin():
    user = make_user()
    commands.bootstrap_admin(ActorContext(user_uuid=None, correlation_id=uuid4()), user.email)
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    commands.confirm_totp(guest(), user.email, PASSWORD, code(secret))
    # отметка шага сбрасывается, чтобы тест мог сразу войти тем же кодом
    TotpDevice.objects.filter(user=user).update(last_used_step=None)
    return user, secret
