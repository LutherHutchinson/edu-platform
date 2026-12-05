import time
from uuid import uuid4

import pyotp

from modules.audit import queries as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import commands, queries
from modules.identity.models import TotpDevice, User
from shared.actor import ActorContext, Role

PASSWORD = "korova-na-lugu-42"
STAFF_ACTOR = ActorContext(user_uuid=uuid4(), correlation_id=uuid4(), roles=(Role("admin"),), mfa_passed=True)


def guest(addr="10.0.0.1"):
    return ActorContext(user_uuid=None, correlation_id=uuid4(), client_addr=addr)


def service():
    return ActorContext(user_uuid=None, correlation_id=uuid4())


def email():
    return f"{uuid4().hex[:12]}@example.test"


def make_user(address=None, addr=None):
    address = address or email()
    commands.register(guest(addr or str(uuid4())), address, PASSWORD, "Тестовый Пользователь")
    return User.objects.get(email=address)


def code(secret, shift=0):
    return pyotp.TOTP(secret).at(time.time() + shift * 30)


def enroll(user):
    """Привязывает и подтверждает устройство; отметка шага сбрасывается, чтобы тест мог сразу войти."""
    secret = commands.enroll_totp(guest(), user.email, PASSWORD).secret
    commands.confirm_totp(guest(), user.email, PASSWORD, code(secret))
    TotpDevice.objects.filter(user=user).update(last_used_step=None)
    return secret


def make_admin():
    user = make_user()
    commands.bootstrap_admin(service(), user.email)
    return user, enroll(user)


def login(user, secret=""):
    return commands.authenticate(guest(), user.email, PASSWORD, code(secret) if secret else "")


def actor_of(session_data):
    return queries.get_actor(session_data.to_session())


def admin_actor():
    return actor_of(login(*make_admin()))


def actions(user):
    return [e.action for e in audit.events_for(STAFF_ACTOR, ObjectRef(USER, user.uuid))]
