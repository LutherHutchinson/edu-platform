"""Граница студенческого SQL: один путь настройки соединения. Основание: контракт sqlite-adapter.md."""

import sqlite3
import sys
from urllib.parse import quote

MIN_PYTHON = (3, 12)
# eponymous-таблицы сборки: json_each и json_tree нужны, остальные показывают внутренности или требуют FTS и R-Tree
ALLOWED_MODULES = {"json_each", "json_tree"}
DENIED_MODULES = {
    "sqlite_dbpage",
    "dbstat",
    "sqlite_stmt",
    "fts3",
    "fts4",
    "fts5",
    "fts3tokenize",
    "fts4aux",
    "fts5vocab",
    "rtree",
    "rtree_i32",
    "geopoly",
}
TABLE_ACTIONS = {sqlite3.SQLITE_READ, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE}

# всё, чего нет в списке, запрещено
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
# студент читает значение, ключи включает хост
READ_ONLY_PRAGMAS = {"foreign_keys"}

ALLOWED_FUNCTIONS = {
    "->",
    "->>",
    "abs",
    "acos",
    "acosh",
    "asin",
    "asinh",
    "atan",
    "atan2",
    "atanh",
    "avg",
    "ceil",
    "ceiling",
    "changes",
    "char",
    "coalesce",
    "concat",
    "concat_ws",
    "cos",
    "cosh",
    "count",
    "cume_dist",
    "current_date",
    "current_time",
    "current_timestamp",
    "date",
    "datetime",
    "degrees",
    "dense_rank",
    "exp",
    "first_value",
    "floor",
    "format",
    "glob",
    "group_concat",
    "hex",
    "ifnull",
    "iif",
    "if",
    "unistr",
    "unistr_quote",
    "instr",
    "json",
    "json_array",
    "json_array_length",
    "json_error_position",
    "json_extract",
    "json_group_array",
    "json_group_object",
    "json_insert",
    "json_object",
    "json_patch",
    "json_pretty",
    "json_quote",
    "json_remove",
    "json_replace",
    "json_set",
    "json_type",
    "json_valid",
    "jsonb",
    "jsonb_array",
    "jsonb_extract",
    "jsonb_group_array",
    "jsonb_group_object",
    "jsonb_insert",
    "jsonb_object",
    "jsonb_patch",
    "jsonb_remove",
    "jsonb_replace",
    "jsonb_set",
    "julianday",
    "lag",
    "last_insert_rowid",
    "last_value",
    "lead",
    "length",
    "like",
    "likelihood",
    "likely",
    "ln",
    "log",
    "log10",
    "log2",
    "lower",
    "ltrim",
    "max",
    "min",
    "mod",
    "nth_value",
    "ntile",
    "nullif",
    "octet_length",
    "percent_rank",
    "pi",
    "pow",
    "power",
    "printf",
    "quote",
    "radians",
    "random",
    "randomblob",
    "rank",
    "replace",
    "round",
    "row_number",
    "rtrim",
    "sign",
    "sin",
    "sinh",
    "soundex",
    "sqlite_version",
    "sqrt",
    "strftime",
    "string_agg",
    "subtype",
    "substr",
    "substring",
    "sum",
    "tan",
    "tanh",
    "time",
    "timediff",
    "total",
    "total_changes",
    "trim",
    "trunc",
    "typeof",
    "unhex",
    "unicode",
    "unixepoch",
    "unlikely",
    "upper",
    "zeroblob",
}
# в образе их нет или они читают файлы и сборку, но другая сборка может их добавить; geopoly это расширение R-Tree
DENIED_FUNCTIONS = {
    "fts5_get_locale",
    "fts5_insttoken",
    "fts5_locale",
    "geopoly_area",
    "geopoly_bbox",
    "geopoly_blob",
    "geopoly_ccw",
    "geopoly_contains_point",
    "geopoly_debug",
    "geopoly_group_bbox",
    "geopoly_json",
    "geopoly_overlap",
    "geopoly_regular",
    "geopoly_svg",
    "geopoly_within",
    "geopoly_xform",
    "load_extension",
    "fts3_tokenizer",
    "readfile",
    "writefile",
    "edit",
    "sqlite_log",
    "optimize",
    "sqlite_source_id",
    "sqlite_compileoption_get",
    "sqlite_compileoption_used",
    "fts5",
    "fts5_source_id",
    "bm25",
    "highlight",
    "snippet",
    "matchinfo",
    "offsets",
    "match",
    "rtreecheck",
    "rtreedepth",
    "rtreenode",
}


class UnsupportedRuntime(RuntimeError):
    pass


def require_runtime():
    if sys.version_info < MIN_PYTHON:
        raise UnsupportedRuntime("нужен Python 3.12 или новее: без setconfig граница неполная")


def authorize(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_PRAGMA:
        name = (arg1 or "").lower()
        if name in READ_ONLY_PRAGMAS and arg2 is not None:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if name in PRAGMAS else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
    if action in TABLE_ACTIONS and (arg1 or "").lower() in DENIED_MODULES:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in ACTIONS else sqlite3.SQLITE_DENY


class Sandboxed(sqlite3.Connection):
    def arm(self):
        self.set_authorizer(authorize)


def open_connection(path, limits):
    """Открывает существующую базу студента; границу и лимиты ставит хост до первого запроса студента."""
    require_runtime()
    conn = sqlite3.connect(f"file:{quote(path)}?mode=rw", uri=True, isolation_level=None, factory=Sandboxed)
    conn.execute("PRAGMA journal_mode=DELETE")
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count={max(1, limits['max_db_bytes'] // page_size)}")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute(f"PRAGMA hard_heap_limit={limits['heap_bytes']}")
    # разбор запроса не прерывается progress_handler, поэтому текст и дерево ограничены заранее
    conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limits["max_length"])
    conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, limits["max_sql"])
    conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 50)
    conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 100)
    for option, value in (
        (sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True),
        (sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False),
        (sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, False),
        (sqlite3.SQLITE_DBCONFIG_ENABLE_FTS3_TOKENIZER, False),
    ):
        conn.setconfig(option, value)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.arm()
    return conn
