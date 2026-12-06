from dataclasses import replace

from modules.courses import queries as courses
from modules.identity import commands as identity
from modules.identity import queries as accounts
from modules.identity.exceptions import Forbidden, NotFound


def issue_for_student(actor, email):
    """Ссылка сброса по email: преподавателю только для его области, админу только для сотрудника."""
    try:
        user = accounts.find_account(actor, email)
    except NotFound as err:
        raise _refusal() from err
    if actor.has_role("teacher") and courses.teaches(actor, user):
        issuer = actor
    elif actor.is_admin:
        # роль teacher у админа не даёт обойти область, поэтому identity видит его только админом
        issuer = replace(actor, roles=tuple(r for r in actor.roles if r.name != "teacher"))
    else:
        raise _refusal()
    try:
        return identity.issue_password_reset(issuer, user)
    except Forbidden as err:
        # сотрудник и чужой вид учётной записи не должны отличаться от остальных отказов
        raise _refusal() from err


def _refusal():
    return NotFound("account is not available")
