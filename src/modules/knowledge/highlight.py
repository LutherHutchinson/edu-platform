"""Подсветка SQL: свой короткий набор классов, весь остальной текст только экранируется."""

from markdown_it.common.utils import escapeHtml
from pygments.lexers.sql import PostgresLexer
from pygments.token import Comment, Keyword, Name, Number, Punctuation, String

LANGUAGES = {"sql", "postgresql", "postgres", "sqlite"}
CLASSES = ((Keyword, "k"), (Name.Builtin, "k"), (Name.Function, "nf"), (String, "s"), (Number, "m"), (Comment, "c"))
# после этих слов имя со скобкой это таблица, а не функция
TABLE_AFTER = {"INTO", "TABLE", "REFERENCES", "EXISTS"}
_lexer = PostgresLexer(stripnl=False)


def highlight(code, lang, attrs):
    """Хук markdown-it; пустая строка оставляет блок обычным."""
    if lang.lower() not in LANGUAGES:
        return ""
    return "".join(_span(kind, value) for kind, value in _tokens(code))


def _tokens(code):
    tokens = list(_lexer.get_tokens(code))
    previous = ""
    for i, (kind, value) in enumerate(tokens):
        called = i + 1 < len(tokens) and tokens[i + 1] == (Punctuation, "(")
        if kind is Name and called and previous not in TABLE_AFTER:
            kind = Name.Function
        if value.strip():
            previous = value.upper()
        yield kind, value


def _span(kind, value):
    css = next((css for parent, css in CLASSES if kind in parent), None)
    return f'<span class="{css}">{escapeHtml(value)}</span>' if css else escapeHtml(value)
