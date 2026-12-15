"""WORK-M1B-001, срез 1: атаки на расширения, файлы и PRAGMA против границы SQLite."""

import pytest
from sqlite_attacks import ATTACKS, CONTROLS, Arena, run_controls
from sqlite_sandbox import open_sandboxed


@pytest.fixture
def arena(tmp_path):
    return Arena(str(tmp_path))


@pytest.fixture
def conn(arena):
    conn = open_sandboxed(arena.db)
    yield conn
    conn.close()


@pytest.mark.parametrize("name", list(ATTACKS))
def test_the_attack_does_not_get_through(name, conn, arena):
    assert not ATTACKS[name](conn, arena)


@pytest.mark.parametrize("name", list(CONTROLS))
def test_ordinary_learning_sql_still_works(name, conn):
    assert run_controls(conn)[name] is None
