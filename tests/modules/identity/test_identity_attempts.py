import pytest
from people import guest

from modules.identity import commands
from modules.identity.exceptions import RateLimited, ValidationError
from modules.identity.models import LoginThrottle

pytestmark = pytest.mark.django_db


def counts():
    return sorted(LoginThrottle.objects.values_list("count", flat=True))


def test_reserved_attempts_are_limited_and_refunded():
    who = guest()
    wanted = [("courses.join", "a", 1)]

    attempts = commands.reserve_attempts(who, wanted)
    with pytest.raises(RateLimited):
        commands.reserve_attempts(who, wanted)
    commands.refund_attempts(who, attempts)

    assert counts() == [1]


def test_refused_set_keeps_only_refused_counter():
    who = guest()
    commands.reserve_attempts(who, [("courses.b", "x", 1)])

    with pytest.raises(RateLimited):
        commands.reserve_attempts(who, [("courses.a", "x", 5), ("courses.b", "x", 1)])

    assert counts() == [0, 2]


@pytest.mark.parametrize(
    "wanted",
    [
        [],
        [("login", "a", 5)],
        [("register", "a", 5)],
        [("courses.a:b", "a", 5)],
        [("courses.a", "", 5)],
        [("courses.a", "a", 0)],
    ],
)
def test_foreign_kinds_and_bad_input_are_rejected(wanted):
    with pytest.raises(ValidationError):
        commands.reserve_attempts(guest(), wanted)

    assert not LoginThrottle.objects.exists()
