import sqlite3
import time


class ScriptTooSlow(Exception):
    pass


class ScriptTooLong(Exception):
    pass


def split_script(text, deadline=None, max_sql=None):
    """Режет скрипт на операторы по sqlite3.complete_statement; границу безопасности это не определяет.

    Незакрытая строка с тысячами `;` даёт квадратичное время, поэтому разбор ограничен сроком запроса.
    """
    parts, buf = [], ""
    for piece in text.split(";"):
        if deadline is not None and time.monotonic() > deadline:
            raise ScriptTooSlow
        buf += piece + ";"
        # оператор длиннее лимита движка всё равно не выполнится, разбирать его дальше незачем
        if max_sql is not None and len(buf) > max_sql:
            raise ScriptTooLong
        if sqlite3.complete_statement(buf):
            if buf.strip(" \t\r\n;"):
                parts.append(buf)
            buf = ""
    tail = buf.rstrip(";").strip()
    if tail:
        parts.append(tail)
    return parts
