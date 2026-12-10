"""Каркас интерфейса (WORK-M1A-017, срез 1)."""

import re
from pathlib import Path

import pytest
from django.contrib.staticfiles import finders
from django.test import Client

SRC = Path(__file__).parents[2] / "src"
PAGES = ["/login", "/register", "/password/reset", "/totp", "/totp/confirm"]

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("url", PAGES)
def test_a_page_uses_the_shared_shell_and_local_assets(url):
    html = Client().get(url).content.decode()

    assert 'data-theme="light"' in html
    assert '<link rel="stylesheet" href="/static/css/app.css">' in html
    assert not re.search(r'(href|src)="(https?:)?//', html)
    assert "<script>" not in html


def test_the_stylesheet_and_fonts_are_served_by_the_platform():
    css = Path(finders.find("css/app.css")).read_text(encoding="utf-8")

    assert "//" not in css
    for font in ("InterVariable.woff2", "JetBrainsMono-Medium.woff2"):
        assert font in css
        assert finders.find(f"fonts/{font}")
    for theme in ("dark", "mid"):
        assert f'[data-theme="{theme}"]' in css


@pytest.mark.parametrize("theme", ["light", "dark", "mid"])
def test_the_chosen_theme_is_kept_on_other_pages(theme):
    client = Client()

    res = client.post("/theme", {"theme": theme, "next": "/register"})

    assert (res.status_code, res.url) == (302, "/register")
    assert f'data-theme="{theme}"' in client.get("/login").content.decode()


@pytest.mark.parametrize("value", ["neon", "", '"><script>'])
def test_an_unknown_theme_is_ignored(value):
    client = Client()
    client.cookies["theme"] = value

    assert 'data-theme="light"' in client.get("/login").content.decode()
    client.post("/theme", {"theme": value, "next": "/login"})
    assert client.cookies["theme"].value == value


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "javascript:alert(1)", ""])
def test_the_switch_never_redirects_outside(target):
    res = Client().post("/theme", {"theme": "dark", "next": target})

    assert res.url == "/login"


def test_the_switch_needs_a_post_with_a_csrf_token():
    assert Client().get("/theme").status_code == 405
    assert Client(enforce_csrf_checks=True).post("/theme", {"theme": "dark"}).status_code == 403


def test_both_module_bases_extend_the_shared_one():
    for name in ("identity", "courses"):
        text = (SRC / f"modules/{name}/templates/{name}/base.html").read_text(encoding="utf-8")
        assert '{% extends "base.html" %}' in text
