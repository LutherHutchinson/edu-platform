"""Подсветка SQL в лекциях и статьях."""

import re

import pytest
from django.conf import settings
from html_support import violations

from modules.knowledge.render import render


def block(code, lang="sql"):
    return render(f"```{lang}\n{code}\n```")


def classes(html):
    return {text: cls for cls, text in re.findall(r'<span class="(\w+)">([^<]*)</span>', html)}


@pytest.mark.parametrize("lang", ["sql", "SQL", "postgresql"])
def test_sql_is_marked_up_by_kind(lang):
    html = block("SELECT COUNT(*) FROM t WHERE a = 'x' AND b > 10 -- note", lang)

    found = classes(html)
    assert found["SELECT"] == found["FROM"] == "k"
    assert found["COUNT"] == "nf"
    assert (found["x"], found["10"]) == ("s", "m")
    assert found["-- note\n"] == "c"
    assert html.startswith("<pre><code class=")


def test_a_table_name_before_a_bracket_is_not_a_function():
    assert "nf" not in classes(block("INSERT INTO orders (id) VALUES (1)")).values()


@pytest.mark.parametrize("lang", ["sql", "python", ""])
def test_markup_inside_a_code_block_stays_text(lang):
    html = block("SELECT '</code></pre><script>alert(1)</script>';", lang)

    assert "<script>" not in html
    assert html.count("</pre>") == 1
    assert violations(html) == []


def test_other_languages_are_left_alone():
    assert "<span" not in block("SELECT = 1", "python")


def test_every_theme_has_syntax_colors():
    css = (settings.STATICFILES_DIRS[0] / "css" / "app.css").read_text(encoding="utf-8")

    for name in ("--syn-kw", "--syn-fn", "--syn-str", "--syn-num", "--syn-com"):
        assert css.count(f"{name}: #") == 3
