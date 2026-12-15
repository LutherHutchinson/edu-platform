"""WORK-M1B-001, срез 2: лимиты ресурсов и отказ процесса."""

import sys

import pytest
from sqlite_limits import ATTACKS, COUNT, FAULTS, no_process_left
from sqlite_runner import run

LINUX = pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS и память контейнера только на Linux")


@pytest.fixture
def db(tmp_path):
    yield str(tmp_path / "student.db")
    # висящих и зомби-процессов после запроса нет (B6)
    assert no_process_left()


@pytest.mark.parametrize("name", [n for n in ATTACKS if not n.startswith(("B2", "B3"))])
def test_the_attack_does_not_get_through(name, db):
    assert not ATTACKS[name](db, "hardened", None)


@LINUX
@pytest.mark.parametrize("name", [n for n in ATTACKS if n.startswith(("B2", "B3"))])
def test_memory_and_disk_attacks_get_a_clean_refusal(name, db):
    assert not ATTACKS[name](db, "hardened", None)


def test_an_ordinary_query_fits_the_limits(db):
    got = run(db, [COUNT.format(stop=" WHERE x < 1000") + "SELECT sum(x) FROM c"])

    assert got["status"] == "ok" and got["rows"] == 1 and got["elapsed"] < 2


@pytest.mark.parametrize("name", [n for n in FAULTS if "памяти" not in n])
def test_a_failed_process_is_a_technical_failure_and_the_next_query_works(name, db):
    assert FAULTS[name](db)


@LINUX
def test_the_memory_limit_of_the_process_holds_without_the_engine_limits(db):
    assert FAULTS["B5 лимит памяти процесса"](db)
