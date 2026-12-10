import re

import pytest
from people import PASSWORD, actor, guest, make_user
from web import get, post, signed_in

from modules.identity import commands, queries
from modules.identity.exceptions import Unauthenticated
from modules.identity.models import PasswordResetToken, RoleAssignment

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "sovsem-novyj-parol-77"


def issued():
    student, issuer = make_user(), make_user()
    RoleAssignment.objects.create(user=issuer, role="teacher", granted_by=issuer)
    reset = commands.issue_password_reset(actor("teacher", user=issuer.uuid), student.uuid)
    return student, reset.token


def send(client, token, data):
    return post(client, "/password/reset", {"token": token, **data})


CSRF = re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"')


def form(password=NEW_PASSWORD, again=None):
    return {"password": password, "password2": again if again is not None else password}


# F-RST-06
def test_student_sets_new_password_by_link():
    student, token = issued()
    session = commands.authenticate(guest(), student.email, PASSWORD, "").to_session()

    page = get(signed_in(), f"/password/reset?token={token}")
    res = send(signed_in(), token, form())

    assert page.status_code == 200
    assert page["Referrer-Policy"] == "no-referrer"
    assert "no-store" in page["Cache-Control"]
    assert res.status_code == 200
    assert commands.authenticate(guest(), student.email, NEW_PASSWORD, "")
    with pytest.raises(Unauthenticated):
        queries.get_actor(session)


def test_mismatch_and_weak_password_keep_the_link_alive():
    student, token = issued()

    mismatch = send(signed_in(), token, form(again="drugoj-parol-9876"))
    weak = send(signed_in(), token, form("short"))

    assert (mismatch.status_code, weak.status_code) == (422, 422)
    assert PasswordResetToken.objects.get().used_at is None
    assert send(signed_in(), token, form()).status_code == 200


# F-RST-07
def test_bad_links_give_one_page():
    _, used = issued()
    send(signed_in(), used, form())
    pages = set()

    for token in [used, "x" * 43, "short"]:
        res = send(signed_in(), token, form())
        assert res.status_code == 409
        pages.add(CSRF.sub("", res.content.decode()))

    assert len(pages) == 1


def test_password_and_token_are_not_logged(caplog):
    _, token = issued()

    with caplog.at_level("DEBUG"):
        send(signed_in(), token, form())
        send(signed_in(), token, form())

    assert NEW_PASSWORD not in caplog.text
    assert token not in caplog.text


# F-RST-14
def test_post_without_csrf_token_is_refused():
    student, token = issued()

    res = send(signed_in(enforce_csrf_checks=True), token, form())

    assert res.status_code == 403
    assert PasswordResetToken.objects.get().used_at is None


# F-RST-15
def test_student_sees_issue_and_use_in_own_events():
    student, token = issued()
    send(signed_in(), token, form())
    client = signed_in(actor(user=student.uuid))

    res = get(client, "/account/settings")

    text = res.content.decode()
    assert res.status_code == 200
    assert "Выдана ссылка сброса пароля" in text
    assert "Пароль изменён по ссылке" in text
    assert token not in text


def test_events_are_only_own_and_need_sign_in():
    student, _ = issued()
    other = make_user()

    assert get(signed_in(), "/account/settings").status_code == 401
    text = get(signed_in(actor(user=other.uuid)), "/account/settings").content.decode()
    assert "Выдана ссылка сброса пароля" not in text
    assert student.email not in text


def test_form_after_validation_error_keeps_the_token():
    _, token = issued()

    page = send(signed_in(), token, form("short")).content.decode()
    kept = re.search(r'name="token" value="([^"]+)"', page)

    assert kept and kept.group(1) == token
    assert send(signed_in(), kept.group(1), form()).status_code == 200


def test_events_page_hides_service_actions():
    student, _ = issued()
    commands.assign_role(actor("admin", user=make_user().uuid), student.uuid, "content", None)

    text = get(signed_in(actor(user=student.uuid)), "/account/settings").content.decode()

    assert "role.assigned" not in text
    assert "Выдана ссылка сброса пароля" in text
