"""WORK-M1B-001, срез 3: снимок под писателем."""

import pytest
from sqlite_snapshot import take

SAFE = ["backup API", "VACUUM INTO"]


@pytest.mark.parametrize("mode", ["delete", "wal"])
@pytest.mark.parametrize("method", SAFE)
def test_a_snapshot_under_a_writer_is_consistent(tmp_path, mode, method):
    assert take(str(tmp_path / "s.db"), mode, method, str(tmp_path / "snap.db")) == []


@pytest.mark.parametrize("mode", ["delete", "wal"])
@pytest.mark.parametrize("method", SAFE)
def test_a_snapshot_after_a_killed_writer_has_no_half_transaction(tmp_path, mode, method):
    assert take(str(tmp_path / "s.db"), mode, method, str(tmp_path / "snap.db"), kill=True) == []
