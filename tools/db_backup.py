import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# клиент берётся из контейнера, поэтому его версия всегда совпадает с сервером
DB = ["docker", "compose", "-f", str(ROOT / "deploy/compose.yaml"), "exec", "-T", "db"]
NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
SYSTEM_DATABASES = {"postgres", "template0", "template1"}

# вместе с объектами считаются заранее выданные права и large objects: восстановление их не уберёт
OBJECTS = """
SELECT (SELECT count(*) FROM pg_default_acl) + (SELECT count(*) FROM pg_largeobject_metadata) + count(*) FROM (
    SELECT relnamespace AS ns FROM pg_class
    UNION ALL SELECT pronamespace FROM pg_proc
    UNION ALL SELECT typnamespace FROM pg_type
    UNION ALL SELECT oid FROM pg_namespace WHERE nspname <> 'public'
) o JOIN pg_namespace n ON n.oid = o.ns
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema';
"""

PROTECTION = """
SELECT count(*) FROM pg_class c
WHERE c.oid = to_regclass('public.audit_auditevent')
    AND NOT has_table_privilege('edu_app', c.oid, 'UPDATE, DELETE, TRUNCATE, TRIGGER')
    AND NOT has_any_column_privilege('edu_app', c.oid, 'UPDATE')
    AND 3 = (
        SELECT count(*) FROM pg_trigger t
        WHERE t.tgrelid = c.oid AND t.tgenabled = 'O'
            AND t.tgname IN ('audit_no_change', 'audit_no_truncate', 'audit_server_stamp')
    );
"""


class BackupError(Exception):
    pass


def backup(path, db):
    """Копия базы и её SHA-256; существующие файлы не перезаписываются."""
    _check_name(db)
    checksum = _checksum_path(path)
    part = path.with_name(path.name + ".part")
    for f in (path, checksum, part):
        if f.exists():
            raise BackupError(f"{f} already exists")
    made = []
    try:
        with _create_private(part) as out:
            made.append(part)
            _run("pg_dump", "-U", _user(), "--format=custom", db, stdout=out)
        with _create_private(checksum) as out:
            made.append(checksum)
            out.write(f"{_sha256(part)}\n".encode())
        # link, а не rename: rename молча затёр бы копию параллельного запуска
        os.link(part, path)
    except BaseException:
        # чужие файлы не трогаем: их мог создать параллельный запуск
        for f in made:
            f.unlink(missing_ok=True)
        raise
    part.unlink()


def restore(path, db):
    """Восстановление в новую или пустую базу одной транзакцией; ничего не удаляет и не очищает."""
    _check_name(db)
    if db in SYSTEM_DATABASES:
        raise BackupError(f"{db} is a system database")
    _verify(path)
    if not _query("postgres", "SELECT 1 FROM pg_database WHERE datname = :'name';", name=db):
        _run("createdb", "-U", _user(), db)
    elif _query(db, OBJECTS) != "0":
        raise BackupError(f"target database {db} is not empty")
    with path.open("rb") as dump:
        _run("pg_restore", "-U", _user(), "--dbname", db, "--single-transaction", "--exit-on-error", stdin=dump)
    if _query(db, PROTECTION) != "1":
        raise BackupError(f"restored, but audit protection is incomplete, do not use {db}")


def _check_name(db):
    if not NAME.fullmatch(db):
        raise BackupError("invalid database name")


def _checksum_path(path):
    return path.with_name(path.name + ".sha256")


def _create_private(path):
    # в копии хеши паролей и персональные данные
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _verify(path):
    checksum = _checksum_path(path)
    if not path.is_file() or not checksum.is_file():
        raise BackupError("backup or its checksum file is missing")
    if checksum.read_text().strip() != _sha256(path):
        raise BackupError("checksum mismatch, the backup is damaged")


def _user():
    return os.environ.get("POSTGRES_USER", "edu")


def _query(db, sql, **variables):
    args = [arg for key, value in variables.items() for arg in ("-v", f"{key}={value}")]
    cmd = ("psql", "-U", _user(), "-d", db, "-tA", "-v", "ON_ERROR_STOP=1", *args)
    return _run(*cmd, input=sql.encode(), stdout=subprocess.PIPE).stdout.decode().strip()


def _run(*cmd, **kwargs):
    res = subprocess.run([*DB, *cmd], stderr=subprocess.PIPE, **kwargs)
    if res.returncode:
        # только первая строка: дальше PostgreSQL цитирует строки таблиц
        lines = res.stderr.decode(errors="replace").strip().splitlines()
        raise BackupError(f"{cmd[0]} failed: {lines[0] if lines else res.returncode}")
    return res


def main(argv=None):
    parser = argparse.ArgumentParser(description="Копия и восстановление платформенной БД")
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("backup")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--db", default=os.environ.get("POSTGRES_DB", "edu"))
    cmd = sub.add_parser("restore")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--into", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            backup(args.file, args.db)
        else:
            restore(args.file, args.into)
    except (BackupError, OSError) as err:
        print(f"db_backup: {err}", file=sys.stderr)
        return 1
    print(f"{args.command}: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
