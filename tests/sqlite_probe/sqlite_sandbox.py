"""Кандидат на границу SQLite для пробы WORK-M1B-001; в production не переносится."""

import sqlite3

from sqlite_attacks import HOST_PAGE_LIMIT


def open_baseline(path):
    """Обычное соединение без границы: от него считается RED."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute(f"PRAGMA max_page_count={HOST_PAGE_LIMIT}")
    return conn


# что студенту можно делать; всё, чего нет в списках, запрещено
ACTIONS = {
    getattr(sqlite3, f"SQLITE_{name}")
    for name in (
        "CREATE_INDEX CREATE_TABLE CREATE_TEMP_INDEX CREATE_TEMP_TABLE CREATE_TEMP_TRIGGER CREATE_TEMP_VIEW "
        "CREATE_TRIGGER CREATE_VIEW DELETE DROP_INDEX DROP_TABLE DROP_TEMP_INDEX DROP_TEMP_TABLE DROP_TEMP_TRIGGER "
        "DROP_TEMP_VIEW DROP_TRIGGER DROP_VIEW INSERT READ SELECT TRANSACTION UPDATE SAVEPOINT RECURSIVE ANALYZE "
        "ALTER_TABLE REINDEX"
    ).split()
}
PRAGMAS = {
    "table_info",
    "table_xinfo",
    "table_list",
    "index_list",
    "index_info",
    "index_xinfo",
    "foreign_key_list",
    "foreign_keys",
    "foreign_key_check",
    "integrity_check",
    "quick_check",
}
# в образе этих функций нет, но другая сборка или расширение их добавит
FUNCTIONS_DENIED = {"load_extension", "fts3_tokenizer", "readfile", "writefile", "edit"}
# студенту разрешено читать, но не менять: хост сам включает проверку ключей
READ_ONLY_PRAGMAS = {"foreign_keys"}


def authorize(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_PRAGMA:
        name = (arg1 or "").lower()
        if name in READ_ONLY_PRAGMAS and arg2 is not None:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if name in PRAGMAS else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() in FUNCTIONS_DENIED else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_OK if action in ACTIONS else sqlite3.SQLITE_DENY


class Sandboxed(sqlite3.Connection):
    def arm(self):
        self.set_authorizer(authorize)


def _secure(conn):
    # то же средствами самого движка, чтобы граница не держалась на одном authorizer
    conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    for option, value in (
        (sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True),
        (sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False),
        (sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, False),
        (sqlite3.SQLITE_DBCONFIG_ENABLE_FTS3_TOKENIZER, False),
    ):
        conn.setconfig(option, value)
    # ключи включает хост до authorizer, студент только читает значение
    conn.execute("PRAGMA foreign_keys=ON")
    conn.arm()


def open_sandboxed(path):
    conn = sqlite3.connect(path, isolation_level=None, factory=Sandboxed)
    conn.execute(f"PRAGMA max_page_count={HOST_PAGE_LIMIT}")
    _secure(conn)
    return conn


def connect(path, boundary, limits, engine):
    """Соединение процесса-исполнителя: границу и лимиты движка хост ставит до первого запроса студента."""
    if not boundary:
        return sqlite3.connect(path, isolation_level=None)
    conn = sqlite3.connect(path, isolation_level=None, factory=Sandboxed)
    if engine:
        conn.execute(f"PRAGMA max_page_count={limits['max_pages']}")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute(f"PRAGMA hard_heap_limit={limits['heap_bytes']}")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limits["max_length"])
        # prepare не прерывается progress_handler, поэтому текст и дерево запроса ограничены заранее
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, limits["max_sql"])
        conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 50)
        conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 100)
    _secure(conn)
    return conn
