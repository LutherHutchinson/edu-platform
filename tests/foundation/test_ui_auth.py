"""Страницы входа по макету (WORK-M1A-017, срез 2)."""

import re

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

FORMS = {
    "/login": {"email": "username", "password": "current-password", "totp": "one-time-code"},
    "/register": {"email": "email", "full_name": "name", "password": "new-password"},
    "/password/reset": {"password": "new-password", "password2": "new-password"},
    "/totp": {"email": "username", "password": "current-password"},
    "/totp/confirm": {"email": "username", "password": "current-password", "totp": "one-time-code"},
}


def page(url):
    return Client().get(url).content.decode()


@pytest.mark.parametrize("url", FORMS)
def test_an_auth_page_is_a_centred_card_with_a_lead(url):
    html = page(url)

    assert '<main class="card auth">' in html
    assert '<p class="lead">' in html
    assert '<form class="stack" method="post"' in html
    assert '<button class="primary" type="submit">' in html


@pytest.mark.parametrize(("url", "fields"), FORMS.items())
def test_fields_keep_their_names_labels_and_autocomplete(url, fields):
    labels = re.findall(r"<label>.*?</label>", page(url), re.S)

    got = {}
    for label in labels:
        got[re.search(r'name="(\w+)"', label).group(1)] = re.search(r'autocomplete="([\w-]+)"', label).group(1)
    assert got == fields


@pytest.mark.parametrize("url", ["/login", "/register", "/totp", "/totp/confirm", "/password/reset"])
def test_secondary_actions_are_buttons(url):
    links = re.findall(r"<a [^>]*>", page(url))

    assert links
    assert all('class="quiet"' in link for link in links)


def test_login_says_who_resets_a_forgotten_password():
    assert "Ссылку для нового пароля выдаёт преподаватель" in page("/login")
