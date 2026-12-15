import sqlite3


def split_script(text):
    """Режет скрипт на операторы по sqlite3.complete_statement; границу безопасности это не определяет."""
    parts, buf = [], ""
    for piece in text.split(";"):
        buf += piece + ";"
        if sqlite3.complete_statement(buf):
            if buf.strip(" \t\r\n;"):
                parts.append(buf)
            buf = ""
    tail = buf.rstrip(";").strip()
    if tail:
        parts.append(tail)
    return parts
