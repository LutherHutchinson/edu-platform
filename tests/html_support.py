from html.parser import HTMLParser
from urllib.parse import urlsplit

ALLOWED_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "code", "pre", "em", "strong", "a", "blockquote",
    "hr", "br", "table", "thead", "tbody", "tr", "th", "td",
}  # fmt: skip
ALLOWED_ATTRS = {"href", "title", "start", "style"}
ALLOWED_SCHEMES = {"http", "https", "mailto", ""}


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.attrs = set(), []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.attrs += attrs

    handle_startendtag = handle_starttag


def violations(html):
    """Всё, что в выводе не из белого списка: теги, атрибуты, схемы ссылок."""
    parser = _Collector()
    parser.feed(html)
    found = [f"tag {t}" for t in parser.tags - ALLOWED_TAGS]
    found += [f"attr {name}" for name, _ in parser.attrs if name not in ALLOWED_ATTRS - {"style"}]
    found += [
        f"href {v}" for name, v in parser.attrs if name == "href" and urlsplit(v or "").scheme not in ALLOWED_SCHEMES
    ]
    return found
