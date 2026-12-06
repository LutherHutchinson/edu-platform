from uuid import uuid4

import pytest
from course_support import ADMIN
from html_support import violations
from knowledge_support import content, new_article, new_lecture
from people import actor, guest, make_user

from modules.audit.models import AuditEvent
from modules.knowledge import queries
from modules.knowledge.exceptions import Forbidden, NotFound, ValidationError
from modules.knowledge.models import Lecture, LectureVersion

pytestmark = pytest.mark.django_db


def reader():
    return actor(user=make_user().uuid)


# F-KNW-09
def test_lecture_and_article_are_read_as_html():
    course = uuid4()
    lecture = new_lecture(content(), course, "intro", "# Введение\n\nТекст")
    article = new_article(content(), "glossary", "# Термины")

    view = queries.get_lecture(reader(), lecture.uuid)
    page = queries.get_article(reader(), article.uuid)

    assert (view.uuid, view.course_uuid, view.slug, view.number) == (lecture.uuid, course, "intro", 1)
    assert "<h1>Введение</h1>" in view.html and "<p>Текст</p>" in view.html
    assert (page.uuid, page.course_uuid, page.slug, page.number) == (article.uuid, None, "glossary", 1)
    assert "<h1>Термины</h1>" in page.html


# F-KNW-10
def test_current_version_is_shown():
    who, course = content(), uuid4()
    first = new_lecture(who, course, "intro", "# Первая")
    new_lecture(who, course, "intro", "# Вторая")

    view = queries.get_lecture(reader(), first.uuid)

    assert view.number == 2
    assert "Вторая" in view.html and "Первая" not in view.html
    assert LectureVersion.objects.count() == 2


# F-KNW-11
@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "<div onclick=alert(1)>x</div>",
        "<iframe src='javascript:alert(1)'></iframe>",
        "<a href='javascript:alert(1)'>x</a>",
        "[x](javascript:alert(1))",
        "[x](JaVaScRiPt:alert(1))",
        "[x](  javascript:alert(1))",
        "[x](&#106;avascript:alert(1))",
        "[x](vbscript:msgbox(1))",
        "[x](data:text/html;base64,PHNjcmlwdD4=)",
        "[x](file:///etc/passwd)",
        "[x](ftp://example.com/a)",
        "[x](tel:+10000000)",
        "<javascript:alert(1)>",
        "![x](javascript:alert(1))",
        "![x](http://tracker.example/pixel.png)",
        "![x](data:image/png;base64,AAAA)",
        "```html\n<script>alert(1)</script>\n```",
        "<style>body{display:none}</style>",
        "<svg onload=alert(1)>",
        "<!-- c --><p>x</p>",
        "[x]: javascript:alert(1)\n\n[x]",
        "<JAVASCRIPT:alert(1)>",
        "[x](java&Tab;script:alert(1))",
        "[x](javascript&colon;alert(1))",
        "[x](%6Aavascript:alert(1))",
        "[x](\ufeffjavascript:alert(1))",
        "[x](\u00a0javascript:alert(1))",
        '[a](http://x "t\\" onmouseover=\\"a")',
        '```"><script>alert(1)</script>\nx\n```',
        "[x](//evil.example/a)",
        "[x](\\\\evil.example)",
        "| a |\n|---|\n| [x](javascript:alert(1)) |",
        "- [x](javascript:alert(1))",
        "> [x](javascript:alert(1))",
        "# [x](javascript:alert(1))",
        "![<b>x</b>](u)",
    ],
)
def test_hostile_markdown_produces_no_executable_html(text):
    lecture = new_lecture(content(), uuid4(), "evil", text)

    html = queries.get_lecture(reader(), lecture.uuid).html

    assert violations(html) == []
    assert "<img" not in html and "<script" not in html.lower() and "<b>" not in html


# F-KNW-12
def test_ordinary_markdown_renders():
    text = "\n\n".join(
        [
            "## Раздел",
            "- один\n- два",
            "1. a\n2. b",
            "`код`",
            "```sql\nSELECT 1;\n```",
            "| a | b |\n|---|---|\n| 1 | 2 |",
            "[сайт](https://example.com/a?b=1) и [почта](mailto:a@example.com) и [локально](/courses/1)",
        ]
    )
    lecture = new_lecture(content(), uuid4(), "ok", text)

    html = queries.get_lecture(reader(), lecture.uuid).html

    for part in ("<h2>Раздел</h2>", "<li>один</li>", "<ol>", "<code>код</code>", "<pre>", "<table>", "<th>a</th>"):
        assert part in html
    for link in ("https://example.com/a?b=1", "mailto:a@example.com", "/courses/1"):
        assert f'href="{link}"' in html
    assert violations(html) == []


def test_image_is_shown_as_its_alt_text_only():
    lecture = new_lecture(content(), uuid4(), "img", "Вот ![схема базы](https://example.com/s.png) рядом")

    html = queries.get_lecture(reader(), lecture.uuid).html

    assert "схема базы" in html
    assert "<img" not in html and "example.com" not in html


# F-KNW-15
def test_reading_writes_nothing():
    lecture = new_lecture(content(), uuid4(), "intro")
    article = new_article(content(), "glossary")
    who = reader()
    events, versions = AuditEvent.objects.count(), LectureVersion.objects.count()
    updated = Lecture.objects.get().updated_at

    for _ in range(2):
        queries.get_lecture(who, lecture.uuid)
        queries.get_article(who, article.uuid)

    assert (AuditEvent.objects.count(), LectureVersion.objects.count()) == (events, versions)
    assert Lecture.objects.get().updated_at == updated


# F-KNW-16
def test_unknown_and_malformed_ids_and_guest():
    for read in (queries.get_lecture, queries.get_article):
        with pytest.raises(NotFound):
            read(reader(), uuid4())
        for bad in ("x", None, 5):
            with pytest.raises(ValidationError):
                read(reader(), bad)
        with pytest.raises(Forbidden):
            read(guest(), uuid4())


def test_admin_context_without_user_is_not_a_reader_shortcut():
    lecture = new_lecture(content(), uuid4(), "intro")

    assert queries.get_lecture(ADMIN, lecture.uuid).uuid == lecture.uuid
