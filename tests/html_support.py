from html.parser import HTMLParser
from urllib.parse import urlsplit

ALLOWED_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "code", "pre", "em", "strong", "a", "blockquote",
    "hr", "br", "table", "thead", "tbody", "tr", "th", "td", "span",
}  # fmt: skip
ALLOWED_ATTRS = {"href", "title", "start", "class"}
# span только от подсветки SQL
SPAN_CLASSES = {"k", "nf", "s", "m", "c"}


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.attrs = set(), []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        # у span свой список классов, остальные атрибуты проверяются общим порядком
        if tag == "span" and [name for name, _ in attrs] == ["class"] and attrs[0][1] in SPAN_CLASSES:
            return
        if tag == "span":
            self.tags.add("span without a highlight class")
        self.attrs += attrs

    handle_startendtag = handle_starttag


def violations(html):
    """Всё, что в выводе не из белого списка: теги, атрибуты, схемы ссылок."""
    parser = _Collector()
    parser.feed(html)
    found = [f"tag {t}" for t in parser.tags - ALLOWED_TAGS]
    found += [f"attr {name}" for name, _ in parser.attrs if name not in ALLOWED_ATTRS]
    found += [f"class {v}" for name, v in parser.attrs if name == "class" and not (v or "").startswith("language-")]
    found += [f"href {v}" for name, v in parser.attrs if name == "href" and not _safe_href(v or "")]
    return found


def _safe_href(href):
    scheme = urlsplit(href).scheme
    if scheme:
        return scheme in {"http", "https", "mailto"}
    return not href.startswith("//") and "\\" not in href
