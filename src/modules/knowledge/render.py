import re

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

from modules.knowledge.highlight import highlight

SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):")
SAFE_SCHEMES = {"http", "https", "mailto"}


def _safe_link(url):
    """Относительные ссылки и http, https, mailto; остальные схемы не становятся ссылками."""
    url = url.strip().lower()
    found = SCHEME.match(url)
    if found:
        return found.group(1) in SAFE_SCHEMES
    # //host это ссылка на чужой сайт, а не относительная
    return not url.startswith("//")


def _image_as_text(self, tokens, idx, options, env):
    # внешние картинки не грузим: студент не должен ходить на чужие адреса сам по себе
    return escapeHtml(tokens[idx].content)


_md = MarkdownIt("commonmark", {"html": False, "highlight": highlight}).enable("table")
_md.validateLink = _safe_link
_md.add_render_rule("image", _image_as_text)


def render(markdown):
    """Сырой HTML в тексте экранируется, поэтому отдельная чистка вывода не нужна."""
    return _md.render(markdown)
