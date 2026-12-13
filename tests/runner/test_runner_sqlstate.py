"""Коды, которые на настоящем кластере без порчи диска не вызвать."""

import pytest

from edu_runner.executor import _server_fault


@pytest.mark.parametrize("code", ["53000", "53100", "53200", "53300", "58000", "58030", "58P01", "XX000", "XX001"])
def test_server_side_codes_are_faults(code):
    assert _server_fault(code)


# 53400 это temp_file_limit самого запроса
@pytest.mark.parametrize("code", ["53400", "54000", "22012", "42601", "P0001", "57014"])
def test_query_codes_are_not_faults(code):
    assert not _server_fault(code)
