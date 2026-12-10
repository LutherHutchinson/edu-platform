"""Страница настроек и форма смены пароля (WORK-M1A-024)."""

import re
import time
from datetime import timedelta

import pytest
from course_support import enroll, make_offering, make_teacher
from django.contrib.sessions.models import Session
from django.test import Client
from django.utils import timezone
from people import PASSWORD, actor, make_admin, make_user
from web import get, post, signed_in

from modules.identity.models import User

pytestmark = pytest.mark.django_db

SETTINGS, CHANGE = "/account/settings", "/account/password"
PROFILE = "/account/profile"
NEW = "sovsem-novyj-parol-77"


def student(name="Анна Сергеева"):
    user = make_user(name)
    return user, signed_in(actor(user=user.uuid))


def form(new=NEW, repeat=None, current=PASSWORD):
    return {"current": current, "new": new, "repeat": new if repeat is None else repeat}


def main(res):
    return re.search(r"<main.*?</main>", res.content.decode(), re.S).group(0)


def test_the_profile_shows_own_data():
    user, client = student()

    res = get(client, PROFILE)
    html = main(res)

    assert res.status_code == 200
    assert "<h1>Мой профиль</h1>" in html
    assert "Анна Сергеева" in html and user.email in html
    assert f'href="{SETTINGS}"' in html
    assert "Группа" not in html
    assert "no-store" in res["Cache-Control"]


def test_an_enrolled_student_sees_the_group_in_the_profile():
    offering = make_offering()
    who = enroll(offering, make_teacher(offering))

    assert "Группа" in main(get(signed_in(who), PROFILE))


def test_the_settings_hold_security_and_appearance_only():
    user, client = student()

    res = get(client, SETTINGS)
    html = main(res)

    assert "<h1>Настройки</h1>" in html
    assert 'action="/account/password"' in html and 'action="/theme"' in html
    assert 'name="totp"' not in html
    assert user.email not in html
    assert "no-store" in res["Cache-Control"]


def test_the_old_events_address_leads_to_the_settings():
    _, client = student()

    res = get(client, "/account/events")

    assert (res.status_code, res["Location"]) == (302, SETTINGS)


def test_a_guest_is_refused():
    assert get(signed_in(), PROFILE).status_code == 401
    assert get(signed_in(), SETTINGS).status_code == 401
    assert post(signed_in(), CHANGE, form()).status_code == 401


def test_the_password_changes_and_this_session_stays():
    user, client = student()
    other = signed_in(actor(user=user.uuid))

    res = post(client, CHANGE, form())

    assert (res.status_code, res["Location"]) == (302, f"{SETTINGS}?changed=1")
    done = main(get(client, res["Location"]))
    assert "Пароль изменён" in done
    assert get(other, SETTINGS).status_code == 401
    assert User.objects.get(pk=user.pk).check_password(NEW)


def test_changing_the_password_does_not_extend_the_session():
    _, client = student()
    session = client.session
    # давний, но ещё живой вход: слишком старый закрыл бы лимит сессии сотрудника
    started = int(time.time()) - 3600
    session["authenticated_at"] = started
    session.save()
    key = session.session_key

    post(client, CHANGE, form())

    assert client.session["authenticated_at"] == started
    assert client.session.session_key != key


@pytest.mark.parametrize(
    "data, said",
    [
        (form(current="ne-tot-parol-123"), "неверный пароль или код"),
        (form(repeat="drugoj-parol-12345"), "не совпадают"),
        (form("korotko"), "короткий"),
    ],
)
def test_a_refusal_keeps_the_form_open_and_echoes_no_password(data, said):
    user, client = student()

    res = post(client, CHANGE, data)
    html = res.content.decode()

    assert res.status_code == 422
    assert said in html
    assert re.search(r"<details[^>]* open", html)
    assert not any(value in html for value in data.values())
    assert User.objects.get(pk=user.pk).check_password(PASSWORD)


def test_too_many_attempts_are_reported(settings):
    settings.LOGIN_FAILURE_LIMIT = 1
    _, client = student()
    post(client, CHANGE, form(current="ne-tot-parol-123"))

    assert post(client, CHANGE, form()).status_code == 429


def test_staff_are_asked_for_a_totp_code():
    user, _ = make_admin()
    client = signed_in(actor("admin", user=user.uuid), mfa=True)

    assert 'name="totp"' in main(get(client, SETTINGS))


def test_the_change_needs_a_csrf_token():
    user, _ = student()
    client = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
    client.force_login(user)

    assert post(client, CHANGE, form()).status_code == 403
    assert User.objects.get(pk=user.pk).check_password(PASSWORD)


def test_a_student_session_keeps_its_old_end():
    user = make_user()
    client = signed_in(actor(user=user.uuid), mfa=False)
    ends = timezone.now() + timedelta(days=1)
    Session.objects.filter(session_key=client.session.session_key).update(expire_date=ends)

    post(client, CHANGE, form())

    left = Session.objects.get(session_key=client.session.session_key).expire_date
    assert abs(left - ends) < timedelta(seconds=5)
