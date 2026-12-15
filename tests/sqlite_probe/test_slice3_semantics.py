"""WORK-M1B-001, срез 3: ключевые отличия SQLite от PostgreSQL зафиксированы как проверяемые факты"""

import sqlite3

import pytest
from sqlite_semantics import CASES, run_sqlite

LITE = {name: script for name, script, _ in CASES}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("S1 внешний ключ по умолчанию", "[(1,)]"),
        ("S2 строка в INTEGER", "[('abc', 'text')]"),
        ("S4 деление на ноль", "[(None,)]"),
        ("S5 LIKE и регистр", "[(1,)]"),
        ("S6 столбец вне GROUP BY", "[(1, 'a')]"),
        ("S8 булево значение", "[(1,)]"),
    ],
)
def test_sqlite_differs_from_postgresql_where_the_report_says(case, expected):
    assert run_sqlite(LITE[case]) == expected


def test_a_strict_table_rejects_a_wrong_type_with_a_constraint_code():
    got = run_sqlite(LITE["S10 STRICT таблица"])

    assert got.startswith("error ") and sqlite3.SQLITE_CONSTRAINT == int(got.split()[1]) & 0xFF
