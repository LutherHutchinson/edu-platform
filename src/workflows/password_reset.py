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
    if not actor.is_admin and not courses.teaches(actor, user):
        raise _refusal()
    try:
        return identity.issue_password_reset(actor, user)
    except Forbidden as err:
        # сотрудник и чужой вид учётной записи не должны отличаться от остальных отказов
        raise _refusal() from err


def _refusal():
    return NotFound("account is not available")
