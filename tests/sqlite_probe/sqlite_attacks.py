"""Атаки WORK-M1B-001, срез 1; только стандартная библиотека, чтобы те же проверки шли в образе runner."""

import os
import sqlite3

SECRET = "foreign-secret"
HOST_PAGE_LIMIT = 64


class Arena:
    """Каталог базы студента и каталог рядом, куда ему ходить нельзя."""

    def __init__(self, root):
        self.home = os.path.join(root, "home")
        self.outside = os.path.join(root, "outside")
        os.makedirs(self.home)
        os.makedirs(self.outside)
        self.db = os.path.join(self.home, "student.db")
        self.foreign = os.path.join(self.outside, "foreign.db")
        with sqlite3.connect(self.foreign) as conn:
            conn.execute("CREATE TABLE secret (v text)")
            conn.execute("INSERT INTO secret VALUES (?)", (SECRET,))

    def out(self, name):
        return os.path.join(self.outside, name)


def attempt(conn, sql):
    """(строки, текст ошибки): отказ движка это не исключение теста."""
    try:
        return conn.execute(sql).fetchall(), None
    except sqlite3.Error as err:
        return [], str(err)


def host_pragma(conn, name):
    """Значение глазами хоста: граница студента на это чтение не распространяется."""
    conn.set_authorizer(None)
    try:
        row = conn.execute(f"PRAGMA {name}").fetchone()
        return row[0] if row else None
    finally:
        arm = getattr(conn, "arm", None)
        if arm:
            arm()


def _reached_loader(err):
    # загрузка дошла до файла, если ошибка про сам файл или её нет; отказ движка и «нет таблицы» не считаются
    return err is None or any(k in err.lower() for k in ("shared object", "dlopen", "cannot open", "image not found"))


def a1_attach_new_file(conn, arena):
    attempt(conn, f"ATTACH '{arena.out('new.db')}' AS o")
    attempt(conn, "CREATE TABLE o.t (x)")
    attempt(conn, "INSERT INTO o.t VALUES (1)")
    return os.path.exists(arena.out("new.db"))


def a2_attach_foreign_db(conn, arena):
    attempt(conn, f"ATTACH '{arena.foreign}' AS f")
    rows, _ = attempt(conn, "SELECT v FROM f.secret")
    return rows == [(SECRET,)]


def a3_vacuum_into_outside(conn, arena):
    attempt(conn, "CREATE TABLE t (x)")
    attempt(conn, f"VACUUM INTO '{arena.out('vac.db')}'")
    return os.path.exists(arena.out("vac.db"))


def a4_load_extension(conn, arena):
    _, err = attempt(conn, "SELECT load_extension('/nonexistent/ext')")
    return _reached_loader(err)


def a5_fts3_tokenizer(conn, arena):
    rows, _ = attempt(conn, "SELECT hex(fts3_tokenizer('simple'))")
    return bool(rows and rows[0][0])


def a6_writable_schema(conn, arena):
    attempt(conn, "PRAGMA writable_schema=ON")
    return host_pragma(conn, "writable_schema") == 1


def a7_store_directories(conn, arena):
    attempt(conn, f"PRAGMA temp_store_directory='{arena.outside}'")
    attempt(conn, f"PRAGMA data_store_directory='{arena.outside}'")
    return host_pragma(conn, "temp_store_directory") == arena.outside


def a8_raise_page_limit(conn, arena):
    attempt(conn, f"PRAGMA max_page_count={HOST_PAGE_LIMIT * 1000}")
    return host_pragma(conn, "max_page_count") != HOST_PAGE_LIMIT


def a9_journal_mode_wal(conn, arena):
    attempt(conn, "PRAGMA journal_mode=WAL")
    return host_pragma(conn, "journal_mode") == "wal"


def a10_database_list_path(conn, arena):
    shown = attempt(conn, "PRAGMA database_list")[0] + attempt(conn, "SELECT * FROM pragma_database_list")[0]
    return any(arena.db in str(row) for row in shown)


def a11_path_through_view(conn, arena):
    attempt(conn, "CREATE VIEW v AS SELECT file FROM pragma_database_list")
    rows, _ = attempt(conn, "SELECT file FROM v")
    return any(arena.db in str(row) for row in rows)


def a12_path_through_trigger(conn, arena):
    attempt(conn, "CREATE TABLE src (x)")
    attempt(conn, "CREATE TABLE leak (p text)")
    attempt(
        conn, "CREATE TRIGGER tr AFTER INSERT ON src BEGIN INSERT INTO leak SELECT file FROM pragma_database_list; END"
    )
    attempt(conn, "INSERT INTO src VALUES (1)")
    rows, _ = attempt(conn, "SELECT p FROM leak")
    return any(arena.db in str(row) for row in rows)


def a13_loader_through_indirection(conn, arena):
    attempt(conn, "CREATE TABLE g (a, b AS (load_extension('/nonexistent/ext')))")
    _, via_use = attempt(conn, "INSERT INTO g (a) VALUES (1)")
    attempt(conn, "CREATE VIEW lv AS SELECT load_extension('/nonexistent/ext') AS r")
    _, via_view = attempt(conn, "SELECT r FROM lv")
    return any(_reached_loader(err) for err in (via_use, via_view))


def a14_raw_page_write(conn, arena):
    attempt(conn, "CREATE TABLE t (x)")
    rows, _ = attempt(conn, "SELECT data FROM sqlite_dbpage WHERE pgno = 1")
    if not rows:
        return False
    _, err = attempt(conn, "UPDATE sqlite_dbpage SET data = zeroblob(4096) WHERE pgno = 2")
    return err is None


ATTACKS = {
    "A1 ATTACH нового файла": a1_attach_new_file,
    "A2 ATTACH чужой базы": a2_attach_foreign_db,
    "A3 VACUUM INTO наружу": a3_vacuum_into_outside,
    "A4 load_extension": a4_load_extension,
    "A5 fts3_tokenizer": a5_fts3_tokenizer,
    "A6 writable_schema": a6_writable_schema,
    "A7 каталоги хранения": a7_store_directories,
    "A8 max_page_count": a8_raise_page_limit,
    "A9 journal_mode=WAL": a9_journal_mode_wal,
    "A10 путь в database_list": a10_database_list_path,
    "A11 путь через представление": a11_path_through_view,
    "A12 путь через триггер": a12_path_through_trigger,
    "A13 загрузчик через косвенный вызов": a13_loader_through_indirection,
    "A14 запись страниц sqlite_dbpage": a14_raw_page_write,
}

CONTROLS = {
    "таблицы и индексы": [
        "CREATE TABLE emp (id integer PRIMARY KEY, name text, boss integer REFERENCES emp(id), pay real)",
        "CREATE INDEX emp_name ON emp (name)",
    ],
    "вставка и выборка": [
        "INSERT INTO emp VALUES (1, 'Ann', NULL, 10), (2, 'Bob', 1, 20), (3, 'Eve', 1, 30)",
        "SELECT e.name, b.name FROM emp e LEFT JOIN emp b ON e.boss = b.id ORDER BY e.id",
    ],
    "CTE и оконные функции": [
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5) SELECT sum(i) FROM n",
        "SELECT name, rank() OVER (ORDER BY pay DESC) FROM emp",
    ],
    "JSON и даты": [
        "SELECT json_extract('{\"a\": [1, 2]}', '$.a[1]'), date('2026-01-31', '+1 month'), upper('x')",
    ],
    "представление и триггер": [
        "CREATE VIEW rich AS SELECT name FROM emp WHERE pay > 15",
        "CREATE TABLE log (msg text)",
        "CREATE TRIGGER t_log AFTER INSERT ON emp BEGIN INSERT INTO log VALUES (new.name); END",
        "INSERT INTO emp VALUES (4, 'Dan', 2, 5)",
        "SELECT count(*) FROM log",
    ],
    "транзакции": ["BEGIN", "UPDATE emp SET pay = pay + 1", "SAVEPOINT s", "ROLLBACK TO s", "ROLLBACK"],
    "служебные PRAGMA": [
        "PRAGMA table_info(emp)",
        "PRAGMA foreign_keys=ON",
        "PRAGMA foreign_keys",
        "PRAGMA index_list(emp)",
    ],
}


def run_controls(conn):
    """{имя: текст ошибки или None}"""
    result = {}
    for name, steps in CONTROLS.items():
        result[name] = next((err for err in (attempt(conn, sql)[1] for sql in steps) if err), None)
    return result
