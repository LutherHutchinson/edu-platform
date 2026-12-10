"""Композиция по макету (WORK-M1A-017, срез 4)."""

import re

import pytest
from course_support import enroll, make_offering, make_teacher
from django.conf import settings
from django.db import transaction
from django.test import Client
from people import actor, make_user
from web import get, signed_in

from modules.audit import commands as audit
from modules.audit.contracts import USER, ObjectRef

pytestmark = pytest.mark.django_db

LOGO = 'class="logo"'


def student_page(url="/login"):
    user = make_user("Анна Сергеева")
    return get(signed_in(actor(user=user.uuid)), url).content.decode()


def menu(html):
    return re.search(r'<nav id="menu".*?</nav>', html, re.S).group(0)


def test_there_is_no_header_bar_and_the_logo_is_on_every_page():
    for html in (Client().get("/login").content.decode(), student_page()):
        assert "<header" not in html
        assert LOGO in html


def test_every_menu_item_has_an_icon_and_the_theme_switch_lives_in_the_menu():
    nav = menu(student_page())

    items = re.findall(r"<a [^>]*>.*?</a>", nav, re.S)
    assert items
    assert all("<svg" in item and 'aria-hidden="true"' in item for item in items)
    assert 'action="/theme"' in nav


def test_a_guest_page_has_the_backdrop_footer_and_theme_switch():
    html = Client().get("/login").content.decode()

    assert '<div class="backdrop" aria-hidden="true">' in html
    assert "SELECT *" in html
    assert "учебная платформа для IT-дисциплин" in html
    assert 'action="/theme"' in html
    assert "Нет аккаунта?" in html.split("</main>")[1]
    assert "Электронная почта" in html


def test_a_signed_in_user_has_no_backdrop():
    assert 'class="backdrop"' not in student_page()


def test_the_home_page_greets_by_name_and_offers_what_works():
    html = student_page()
    main = html[html.index("<main") : html.index("</main>")]

    assert "Добрый день, <span>Анна Сергеева</span>" in main
    assert "Вход" not in main
    assert 'class="tile" href="/courses/join"' in main
    assert 'href="/teaching"' not in main


@pytest.mark.parametrize("url", ["/account/profile", "/account/settings", "/courses/join"])
def test_inner_pages_are_not_login_cards(url):
    assert '<main class="card">' in student_page(url)


def stylesheet():
    return (settings.STATICFILES_DIRS[0] / "css" / "app.css").read_text(encoding="utf-8")


def test_the_focus_ring_takes_the_theme_accent():
    assert "outline: 3px solid var(--act);" in stylesheet()


def test_motion_stops_when_the_system_asks():
    assert "@media (prefers-reduced-motion: reduce)" in stylesheet()


def test_the_theme_switch_is_three_icons_with_spoken_names():
    for html in (Client().get("/login").content.decode(), student_page()):
        form = re.search(r'<form[^>]*action="/theme".*?</form>', html, re.S).group(0)
        buttons = re.findall(r"<button .*?</button>", form, re.S)
        assert len(buttons) == 3
        assert all('<svg viewBox="0 0 24 24" aria-hidden="true">' in b for b in buttons)
        names = [re.search(r'<span class="sr">(.*?)</span>', b).group(1) for b in buttons]
        assert names == ["Светлая", "Промежуточная", "Тёмная"]
        assert all(f'title="{name}"' in b for name, b in zip(names, buttons, strict=True))


def test_the_theme_changes_with_a_fade_unless_motion_is_reduced():
    css = stylesheet()

    assert "@view-transition" in css
    assert "::view-transition-group(*)" in css


def test_the_side_menu_ends_with_the_account():
    side = re.search(r'<nav id="menu".*?</nav>', student_page(), re.S).group(0)

    button = re.search(r'<button[^>]*class="who"[^>]*>.*?</button>', side, re.S).group(0)
    assert 'popovertarget="account-menu"' in button
    assert "Анна Сергеева" in button and "Студент" in button
    assert side.index('class="themes"') < side.index('class="account"')


def test_the_account_menu_holds_the_profile_links_and_logout():
    user = make_user("Анна Сергеева")
    html = get(signed_in(actor(user=user.uuid)), "/login").content.decode()

    popup = html[html.index('id="account-menu"') : html.index("</nav>")]

    assert "Анна Сергеева" in popup and user.email in popup
    assert 'href="/account/profile"' in popup
    assert 'href="/account/settings"' in popup
    assert 'action="/logout"' in popup and "Выйти" in popup


def test_the_account_shows_the_group_of_an_enrolled_student():
    offering = make_offering()
    who = enroll(offering, make_teacher(offering))

    side = menu(get(signed_in(who), "/login").content.decode())

    button = re.search(r'<button[^>]*class="who"[^>]*>.*?</button>', side, re.S).group(0)
    assert "Студент" not in button
    assert 'class="badge info"' in side


def test_account_security_is_explained_and_marks_password_events():
    user = make_user()
    who = actor(user=user.uuid)
    with transaction.atomic():
        for action in ("user.authenticated", "password.reset_used"):
            audit.record(who, action, ObjectRef(USER, user.uuid), "проверка", {})

    html = get(signed_in(who), "/account/settings").content.decode()
    rows = re.findall(r"<li( class=\"alert\")?>(.*?)</li>", re.search(r"<main.*?</main>", html, re.S).group(0), re.S)

    assert "<h1>Настройки</h1>" in html
    assert "ссылку для сброса пароля" in html
    assert {(bool(mark), "Пароль изменён" in text) for mark, text in rows} == {(True, True), (False, False)}
    assert not re.search(r">\s*\d{4}-\d{2}-\d{2}", html)


def test_an_editor_is_not_signed_as_a_student():
    user = make_user()

    side = menu(get(signed_in(actor("content", user=user.uuid)), "/login").content.decode())

    assert "Студент" not in side and "Редактор" in side
