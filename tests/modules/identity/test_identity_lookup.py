from uuid import uuid4

import pytest
from people import actor, guest, make_user

from modules.identity import queries
from modules.identity.exceptions import Forbidden, NotFound

pytestmark = pytest.mark.django_db


def test_admin_finds_user_by_email_in_any_case():
    user = make_user()

    assert queries.find_user(actor("admin"), f" {user.email.upper()} ") == user.uuid


def test_unknown_email_is_not_found():
    with pytest.raises(NotFound):
        queries.find_user(actor("admin"), "nobody@example.test")


@pytest.mark.parametrize("who", [actor(), actor("teacher"), actor("admin", mfa=False), guest()])
def test_only_admin_finds_users(who):
    with pytest.raises(Forbidden):
        queries.find_user(who, make_user().email)


@pytest.mark.parametrize("role", ["teacher", "admin"])
def test_staff_reads_user_cards(role):
    user = make_user("Анна Тестова")
    make_user()

    cards = queries.get_users(actor(role), [user.uuid, uuid4()])

    assert [(c.uuid, c.email, c.full_name) for c in cards] == [(user.uuid, user.email, "Анна Тестова")]


@pytest.mark.parametrize("who", [actor(), actor("content"), actor("teacher", mfa=False), guest()])
def test_only_staff_reads_user_cards(who):
    with pytest.raises(Forbidden):
        queries.get_users(who, [make_user().uuid])
