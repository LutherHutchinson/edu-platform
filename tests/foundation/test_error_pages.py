"""Особые страницы по макетам: 404, 403, 500 и устаревшая страница."""

import pytest
from django.template.loader import render_to_string


@pytest.mark.parametrize(
    "template, heading, link",
    [
        ("404.html", "Мы потеряли эту страницу", 'href="/reference"'),
        ("403.html", "Сюда вход закрыт", "Почему так"),
        ("500.html", "Что-то сломалось у нас", "Обновить страницу"),
        ("403_csrf.html", "Страница устарела", "Войти снова"),
    ],
)
def test_special_pages_follow_the_design(template, heading, link):
    html = render_to_string(template)

    assert f"<h1>{heading}</h1>" in html
    assert link in html
    assert 'class="art' in html
    assert "<form" not in html
    assert "<script" not in html
