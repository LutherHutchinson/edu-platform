from pathlib import Path

import pytest

import db_backup as tool


@pytest.fixture
def dumping(monkeypatch):
    """pg_dump заменён записью байтов: проверяется только работа с файлами."""
    monkeypatch.setattr(tool, "_run", lambda *cmd, **kw: kw["stdout"].write(b"loser"))


def rival(monkeypatch, files):
    """Параллельный запуск создаёт свои файлы уже после проверки, что путь свободен."""
    create = tool._create_private

    def create_after_rival(path):
        while files:
            f = files.pop()
            f.write_bytes(b"winner")
        return create(path)

    monkeypatch.setattr(tool, "_create_private", create_after_rival)


def contents(folder):
    return {f.name: f.read_bytes() for f in Path(folder).iterdir()}


@pytest.mark.parametrize(
    "names",
    [("x.dump.part", "x.dump.sha256"), ("x.dump", "x.dump.sha256"), ("x.dump",)],
    ids=["still dumping", "finished", "published"],
)
def test_losing_backup_keeps_rival_files(tmp_path, monkeypatch, dumping, names):
    rival(monkeypatch, [tmp_path / name for name in names])

    with pytest.raises(FileExistsError):
        tool.backup(tmp_path / "x.dump", "edu")

    assert contents(tmp_path) == dict.fromkeys(names, b"winner")


def test_backup_publishes_dump_and_checksum(tmp_path, dumping):
    tool.backup(tmp_path / "x.dump", "edu")

    assert sorted(contents(tmp_path)) == ["x.dump", "x.dump.sha256"]


@pytest.mark.parametrize("db", ["postgres", "template0", "template1"])
def test_restore_refuses_system_database(tmp_path, monkeypatch, dumping, db):
    tool.backup(tmp_path / "x.dump", "edu")
    calls = []
    # настоящий restore здесь недопустим: он записал бы в служебную базу кластера
    monkeypatch.setattr(tool, "_run", lambda *cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(tool, "_query", lambda *args, **kw: calls.append(args) or "1")

    with pytest.raises(tool.BackupError, match="system database"):
        tool.restore(tmp_path / "x.dump", db)

    assert calls == []
