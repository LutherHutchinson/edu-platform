"""Боковое меню и страницы ошибок (WORK-M1A-017, срез 3)."""

import re

import pytest
from django.template.loader import render_to_string
from django.test import Client
from people import actor, make_user
from web import get, post, signed_in

pytestmark = pytest.mark.django_db

JOIN, EVENTS, TEACHING, ISSUE = "/courses/join", "/account/settings", "/teaching", "/password/issue"
PROFILE = "/account/settings#profile"


def menu(html):
    found = re.search(r'<nav id="menu".*?</nav>', html, re.S)
    return found and found.group(0)


def links(*roles, mfa=False):
    user = make_user()
    html = get(signed_in(actor(*roles, user=user.uuid), mfa=mfa), "/login").content.decode()
    return set(re.findall(r'href="([^"]+)"', menu(html)))


def test_a_guest_has_no_menu():
    assert menu(Client().get("/login").content.decode()) is None


def test_a_student_menu_has_no_staff_items():
    assert links() == {"/login", "/my/courses", "/reference", JOIN, EVENTS, PROFILE}


def test_a_teacher_with_the_second_factor_sees_the_staff_items():
    assert links("teacher", mfa=True) == {"/login", EVENTS, PROFILE, TEACHING, ISSUE}


def test_issuing_a_link_is_not_offered_without_the_second_factor():
    assert ISSUE not in links("teacher")


def test_the_menu_opens_by_a_button_and_has_logout():
    html = get(signed_in(actor(user=make_user().uuid)), "/login").content.decode()

    assert 'popovertarget="menu"' in html
    assert re.search(r'<nav id="menu"[^>]* popover', html)
    assert 'action="/logout"' in menu(html)
    assert 'aria-current="page"' in menu(html)


@pytest.mark.parametrize("url", [JOIN, TEACHING, ISSUE])
def test_inner_pages_use_the_shared_shell(url):
    user = make_user()

    html = get(signed_in(actor("teacher", user=user.uuid), mfa=True), url).content.decode()

    assert menu(html)
    assert '<link rel="stylesheet" href="/static/css/app.css">' in html


def test_a_missing_page_says_nothing_technical(settings):
    settings.DEBUG = False

    res = Client().get("/secret-table-name")
    html = res.content.decode()

    assert res.status_code == 404
    assert "Страница не найдена" in html
    assert "/static/css/app.css" in html
    assert "secret-table-name" not in html


def test_a_server_error_page_renders_without_any_context():
    html = render_to_string("500.html")

    assert "Что-то пошло не так" in html
    assert "/static/css/app.css" in html
    assert "<form" not in html


def test_a_denied_page_is_ready():
    assert "Нет доступа" in render_to_string("403.html")


def test_a_stale_form_gets_a_readable_page():
    res = Client(enforce_csrf_checks=True).post("/login", {"email": "a@example.test"})

    assert res.status_code == 403
    assert "Страница устарела" in res.content.decode()


@pytest.mark.parametrize("role", ["teacher", "admin"])
def test_staff_are_not_offered_to_join_a_course(role):
    assert JOIN not in links(role, mfa=True)


def test_the_theme_switch_keeps_the_query_of_the_page():
    html = Client().get("/password/reset?token=abc123").content.decode()

    assert 'name="next" value="/password/reset?token=abc123"' in html


def test_a_page_that_answers_a_form_has_no_theme_switch():
    html = Client().post("/login", {"email": "a@example.test", "password": "wrong"}).content.decode()

    assert 'action="/theme"' not in html


def test_error_pages_do_not_look_up_the_user(monkeypatch):
    client = signed_in(actor(user=make_user().uuid), enforce_csrf_checks=True)

    def broken(session):
        raise RuntimeError("database is down")

    monkeypatch.setattr("modules.identity.queries.get_actor", broken)

    assert get(client, "/no-such-page").status_code == 404
    assert post(client, "/courses/join").status_code == 403


def test_the_phone_menu_can_be_closed_by_a_button():
    html = get(signed_in(actor(user=make_user().uuid)), "/login").content.decode()

    assert 'popovertargetaction="hide"' in menu(html)


def test_account_security_opens_from_the_account_block_not_from_the_list():
    side = menu(get(signed_in(actor(user=make_user().uuid)), "/login").content.decode())

    account = side[side.index('class="account"') :]
    assert f'href="{EVENTS}"' in account
    assert side.count(f'href="{EVENTS}"') == 1
