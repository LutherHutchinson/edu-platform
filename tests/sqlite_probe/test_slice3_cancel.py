"""WORK-M1B-001, срез 3: отмена запроса."""

from sqlite_cancel import (
    d1_interrupt_keeps_connection,
    d2_statement_is_atomic,
    d3_transaction_state,
    d4_cancel_by_parent,
)


def test_interrupt_stops_the_query_and_the_connection_keeps_working(tmp_path):
    assert d1_interrupt_keeps_connection(str(tmp_path / "s.db"))


def test_an_interrupted_statement_rolls_back_entirely(tmp_path):
    assert d2_statement_is_atomic(str(tmp_path / "s.db"))


def test_an_interrupted_write_in_a_transaction_rolls_back_the_whole_transaction(tmp_path):
    assert d3_transaction_state(str(tmp_path / "s.db")) == {"in_transaction": False, "rows": 0}


def test_a_cancel_by_the_parent_is_not_a_timeout(tmp_path):
    assert d4_cancel_by_parent(str(tmp_path / "s.db"))
