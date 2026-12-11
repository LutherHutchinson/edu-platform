"""Подсветка SQL, Python и терминала: свой короткий набор классов, весь остальной текст только экранируется."""

from markdown_it.common.utils import escapeHtml
from pygments.lexers.python import PythonLexer
from pygments.lexers.shell import BashLexer, BashSessionLexer
from pygments.lexers.sql import PostgresLexer
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, Punctuation, String, Text

CLASSES = (
    (Keyword, "k"),
    (Operator.Word, "k"),
    (Name.Builtin, "k"),
    (Name.Function, "nf"),
    (Name.Decorator, "nf"),
    (String, "s"),
    (Number, "m"),
    (Comment, "c"),
    (Generic.Prompt, "c"),
)
# после этих слов имя со скобкой это таблица, а не функция
TABLE_AFTER = {"INTO", "TABLE", "REFERENCES", "EXISTS"}
# после них в shell начинается новая команда
COMMAND_AFTER = {"|", "||", "&&", ";", "&", "(", "$(", "then", "do", "else"}


def highlight(code, lang, attrs):
    """Хук markdown-it; пустая строка оставляет блок обычным."""
    if lang.lower() not in LANGUAGES:
        return ""
    lexer, mark = LANGUAGES[lang.lower()]
    return "".join(_span(kind, value) for kind, value in mark(list(lexer.get_tokens(code))))


def _sql(tokens):
    previous = ""
    for i, (kind, value) in enumerate(tokens):
        if kind is Name and _called(tokens, i) and previous not in TABLE_AFTER:
            kind = Name.Function
        if value.strip():
            previous = value.upper()
        yield kind, value


def _python(tokens):
    for i, (kind, value) in enumerate(tokens):
        if kind in (Name, Name.Builtin) and _called(tokens, i):
            kind = Name.Function
        yield kind, value


def _shell(tokens):
    """Лексер не отличает имя команды от аргумента, поэтому следим за позицией сами."""
    start = True
    for kind, value in tokens:
        word = value.strip()
        if start and kind is Text and word:
            kind = Name.Function
        if word:
            start = word in COMMAND_AFTER or kind is Generic.Prompt
        if "\n" in value:
            start = True
        yield kind, value


def _called(tokens, i):
    return i + 1 < len(tokens) and tokens[i + 1] == (Punctuation, "(")


def _span(kind, value):
    css = next((css for parent, css in CLASSES if kind in parent), None)
    return f'<span class="{css}">{escapeHtml(value)}</span>' if css else escapeHtml(value)


def _languages():
    sql = (PostgresLexer(stripnl=False), _sql)
    python = (PythonLexer(stripnl=False), _python)
    shell = (BashLexer(stripnl=False), _shell)
    session = (BashSessionLexer(stripnl=False), _shell)
    return (
        dict.fromkeys(("sql", "postgresql", "postgres", "sqlite"), sql)
        | dict.fromkeys(("python", "py"), python)
        | dict.fromkeys(("bash", "sh", "shell"), shell)
        | dict.fromkeys(("console", "terminal"), session)
    )


LANGUAGES = _languages()
