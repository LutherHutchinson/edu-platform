import os
import re
import sqlite3
import stat
import threading
from urllib.parse import quote

from edu_runner.sqlite.executor import adapter_limits
from edu_runner.sqlite.process import run_query

DB_NAME = re.compile(r"env_[0-9a-f]{16}")
SNAPSHOT_NAME = re.compile(r"snap_[0-9a-f]{16}")
MAX_GENERATION = 2**31 - 1
CATALOG_COLUMNS = 1000
CATALOG_BYTES = 1_000_000
SCRIPT_TIMEOUT_MS = 10_000
SCRIPT_BYTES = 400_000
SNAPSHOTS = "snapshots"
# журнал и служебные файлы режима WAL; рядом с базой в штатной работе их нет, но остаток надо убрать
SIDE_FILES = ("-journal", "-wal", "-shm")


class StoreError(Exception):
    def __init__(self, code, message=""):
        super().__init__(code, message)
        self.code = code
        self.message = message


class Store:
    """Файлы баз SQLite на томе runner: по файлу на пару среда и поколение, снимки отдельно."""

    def __init__(self, root):
        self.root = root
        self._guard = threading.Lock()
        self._locks = {}

    def path(self, db, generation):
        _check_db(db)
        _check_generation(generation)
        return os.path.join(self.root, db, f"g{generation}.db")

    def snapshot_path(self, snap):
        _check_snapshot(snap)
        return os.path.join(self.root, SNAPSHOTS, f"{snap}.db")

    def create(self, db, generation, script, max_db_bytes, timeout_ms=SCRIPT_TIMEOUT_MS):
        """Файл появляется под своим именем только после успеха скрипта; повтор готовой базы ничего не меняет."""
        final = self.path(db, generation)
        with self._lock(db):
            if _regular(final):
                return "exists"
            folder = os.path.dirname(final)
            os.makedirs(folder, exist_ok=True)
            tmp = _build_path(folder, generation)
            _remove(tmp)
            # адаптер открывает существующий файл, поэтому пустую базу заводим здесь
            sqlite3.connect(tmp).close()
            try:
                self._run_script(folder, tmp, script, max_db_bytes, timeout_ms)
                os.replace(tmp, final)
            except BaseException:
                _remove(tmp)
                raise
            return "created"

    def ready(self, db, generation):
        return _regular(self.path(db, generation))

    def size(self, db, generation):
        return _size(self.path(db, generation))

    def drop(self, db, generation):
        final = self.path(db, generation)
        with self._lock(db):
            _remove(final)
            _remove(_build_path(os.path.dirname(final), generation))
            with _quiet():
                os.rmdir(os.path.dirname(final))

    def catalog(self, db, generation):
        """{таблица: [столбцы]}; читается только метаданными, схема студента не вычисляется."""
        src = self.path(db, generation)
        if not _regular(src):
            raise StoreError("missing")
        _recover(src)
        conn = _open_ro(src)
        try:
            names = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            tables, left, budget = {}, CATALOG_COLUMNS, CATALOG_BYTES
            for name in names:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({_quote(name)})")][:left]
                budget -= len(name) + sum(len(c) for c in cols)
                if budget < 0:
                    break
                tables[name] = cols
                left -= len(cols)
                if left <= 0:
                    break
            return tables
        except sqlite3.Error as err:
            raise StoreError("unavailable", type(err).__name__) from err
        finally:
            conn.close()

    def take(self, db, generation, snap, max_db_bytes):
        """Снимок через backup; вызывающий обязан заморозить базу, иначе копия может быть несогласованной."""
        src = self.path(db, generation)
        dest = self.snapshot_path(snap)
        if not _regular(src):
            raise StoreError("missing")
        with self._lock(snap):
            return self._copy(src, dest, max_db_bytes)

    def restore(self, snap, db, generation, max_db_bytes):
        src = self.snapshot_path(snap)
        final = self.path(db, generation)
        if not _regular(src):
            raise StoreError("snapshot_missing")
        with self._lock(db):
            os.makedirs(os.path.dirname(final), exist_ok=True)
            return self._copy(src, final, max_db_bytes, _build_path(os.path.dirname(final), generation))

    def drop_snapshot(self, snap):
        final = self.snapshot_path(snap)
        with self._lock(snap):
            _remove(final)
            _remove(_snapshot_tmp(final))

    def leftovers(self):
        folder = os.path.join(self.root, SNAPSHOTS)
        names = set()
        for entry in _listdir(folder):
            name = entry.removesuffix(".db")
            if entry.endswith(".db") and SNAPSHOT_NAME.fullmatch(name) and _regular(os.path.join(folder, entry)):
                names.add(name)
        return names

    def _run_script(self, folder, tmp, script, max_db_bytes, timeout_ms):
        limits = adapter_limits(
            {
                "timeout_ms": timeout_ms,
                "max_rows": 1,
                "max_bytes": 10_000,
                "max_db_bytes": max_db_bytes,
                # 100 000 символов скрипта в UTF-8 занимают до 4 байт на символ
                "max_sql": SCRIPT_BYTES,
            }
        )
        res = run_query(folder, tmp, script, limits, profile="template")
        status = res["status"]
        if status == "ok":
            return
        message = res.get("error") or res.get("reason", "")
        if status == "limit":
            raise StoreError("limit", message)
        if status in ("sql_error", "timeout", "cancelled"):
            raise StoreError("script_failed", message or status)
        raise StoreError("unavailable", message)

    def _copy(self, src, final, max_db_bytes, tmp=None):
        """Копирование страниц backup во временный файл и атомарное переименование."""
        if os.lstat(src).st_size > max_db_bytes:
            raise StoreError("too_large")
        os.makedirs(os.path.dirname(final), exist_ok=True)
        tmp = tmp or _snapshot_tmp(final)
        _remove(tmp)
        _recover(src)
        source = _open_ro(src)
        try:
            dest = sqlite3.connect(tmp)
            try:
                source.backup(dest)
            finally:
                dest.close()
            size = os.lstat(tmp).st_size
            if size > max_db_bytes:
                raise StoreError("too_large")
            # старый журнал убитого запроса откатил бы свежий файл, поэтому чистим его до подмены
            for side in SIDE_FILES:
                _remove_one(final + side)
            os.replace(tmp, final)
            return size
        except sqlite3.Error as err:
            raise StoreError("unavailable", type(err).__name__) from err
        finally:
            source.close()
            _remove(tmp)

    def _lock(self, key):
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, kind, err, tb):
        return kind is not None and issubclass(kind, OSError)


def _recover(path):
    """Горячий журнал после убитого запроса: откат делает открытие на запись, схема при этом не вычисляется."""
    if not any(_regular(path + side) for side in SIDE_FILES):
        return
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchall()
    except sqlite3.Error as err:
        raise StoreError("unavailable", type(err).__name__) from err
    finally:
        conn.close()


def _open_ro(path):
    conn = sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True, isolation_level=None)
    # backup и метаданные не вычисляют схему, но ограничения оставляем на случай неожиданного пути выполнения
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
    return conn


def _check_db(db):
    if not isinstance(db, str) or not DB_NAME.fullmatch(db):
        raise StoreError("invalid_name")


def _check_snapshot(snap):
    if not isinstance(snap, str) or not SNAPSHOT_NAME.fullmatch(snap):
        raise StoreError("invalid_name")


def _check_generation(generation):
    if type(generation) is not int or not 1 <= generation <= MAX_GENERATION:
        raise StoreError("invalid_name")


def _build_path(folder, generation):
    return os.path.join(folder, f".build-g{generation}.db")


def _snapshot_tmp(final):
    return os.path.join(os.path.dirname(final), f".tmp-{os.path.basename(final)}")


def _regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _size(path):
    try:
        info = os.lstat(path)
    except OSError as err:
        raise StoreError("missing") from err
    if not stat.S_ISREG(info.st_mode):
        raise StoreError("missing")
    return info.st_size


def _remove_one(path):
    with _quiet():
        os.remove(path)


def _remove(path):
    for name in (path, *(path + side for side in SIDE_FILES)):
        _remove_one(name)


def _listdir(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def _quote(name):
    return '"' + name.replace('"', '""') + '"'
