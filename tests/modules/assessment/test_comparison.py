import pytest

from modules.assessment.comparison import matches


def table(columns, rows):
    return {"columns": columns, "rows": rows}


def runner(columns, rows):
    return {"columns": [{"name": c, "type": "int4"} for c in columns], "rows": rows}


# AC-010-12
def test_the_row_order_does_not_matter_unless_it_is_required():
    expected = table(["n"], [[1], [2], [3]])

    assert matches(expected, runner(["n"], [[3], [1], [2]]), ordered=False)
    assert not matches(expected, runner(["n"], [[3], [1], [2]]), ordered=True)
    assert matches(expected, runner(["n"], [[1], [2], [3]]), ordered=True)


def test_duplicate_rows_are_counted():
    expected = table(["n"], [[1], [1], [2]])

    assert matches(expected, runner(["n"], [[2], [1], [1]]), ordered=False)
    assert not matches(expected, runner(["n"], [[1], [2], [2]]), ordered=False)
    assert not matches(expected, runner(["n"], [[1], [2]]), ordered=False)
    assert not matches(expected, runner(["n"], [[1], [1], [1], [2]]), ordered=False)


def test_empty_results_match_each_other_and_nothing_else():
    assert matches(table(["n"], []), runner(["n"], []), ordered=False)
    assert not matches(table(["n"], []), runner(["n"], [[1]]), ordered=False)
    assert not matches(table(["n"], [[1]]), runner(["n"], []), ordered=False)


@pytest.mark.parametrize("columns", [["m"], ["N"], ["n", "m"], []], ids=["name", "case", "extra column", "no columns"])
def test_the_columns_must_be_the_same_names_in_the_same_order(columns):
    assert not matches(table(["n"], [[1]]), runner(columns, [[1]]), ordered=False)


def test_the_order_of_the_columns_matters():
    assert matches(table(["a", "b"], [[1, 2]]), runner(["a", "b"], [[1, 2]]), ordered=False)
    assert not matches(table(["a", "b"], [[1, 2]]), runner(["b", "a"], [[2, 1]]), ordered=False)


def test_a_row_of_another_width_does_not_match():
    assert not matches(table(["a", "b"], [[1, 2]]), runner(["a", "b"], [[1]]), ordered=False)


# AC-007-01: numeric приходит строкой
@pytest.mark.parametrize(
    ("expected", "actual"),
    [(3, "3"), (3, 3), ("3.5", "3.50"), (0, "-0"), (1000, "1000.000"), (-2, "-2")],
)
def test_numbers_are_compared_as_numbers(expected, actual):
    assert matches(table(["x"], [[expected]]), runner(["x"], [[actual]]), ordered=False)


@pytest.mark.parametrize(
    ("expected", "actual"),
    [(3, "4"), (3, "3.01"), ("abc", "ABC"), ("abc", " abc"), (None, "NULL"), (None, ""), (True, 1), ("1", "a1")],
)
def test_other_values_must_be_equal(expected, actual):
    assert not matches(table(["x"], [[expected]]), runner(["x"], [[actual]]), ordered=False)


def test_null_matches_null_and_text_matches_the_same_text():
    assert matches(table(["x", "y"], [[None, "abc"]]), runner(["x", "y"], [[None, "abc"]]), ordered=False)


def test_booleans_match_booleans():
    assert matches(table(["x"], [[True]]), runner(["x"], [[True]]), ordered=False)
    assert not matches(table(["x"], [[True]]), runner(["x"], [[False]]), ordered=False)


def test_plain_column_names_are_accepted_too():
    assert matches(table(["n"], [[1]]), {"columns": ["n"], "rows": [[1]]}, ordered=False)


@pytest.mark.parametrize("column_type", ["text", "varchar", "bpchar", "99999"])
@pytest.mark.parametrize("actual_code", ["7", 7])
def test_text_codes_keep_leading_zeroes(column_type, actual_code):
    expected = table(["code"], [["007"]])
    actual = table([{"name": "code", "type": column_type}], [[actual_code]])

    assert not matches(expected, actual, ordered=False)
    assert matches(expected, table(actual["columns"], [["007"]]), ordered=False)


def test_numeric_and_text_columns_are_compared_independently():
    columns = [{"name": "amount", "type": "numeric"}, {"name": "code", "type": "text"}]
    expected = table(["amount", "code"], [["7.50", "007"], ["7.50", "7"]])

    assert matches(expected, table(columns, [["7.500", "7"], ["7.5", "007"]]), ordered=False)
    assert not matches(expected, table(columns, [["7.500", "7"], ["7.5", "7"]]), ordered=False)


@pytest.mark.parametrize(
    ("code", "column_type", "actual_code"),
    [
        ("007", "int4", 7),
        ("000", "int8", 0),
        ("-007", "int4", -7),
        ("007", "numeric", "7.00"),
        ("00.7", "numeric", "0.7"),
        ("００７", "int4", 7),
    ],
)
def test_casting_zero_padded_codes_does_not_match(code, column_type, actual_code):
    expected = table(["code"], [[code]])
    actual = table([{"name": "code", "type": column_type}], [[actual_code]])

    assert not matches(expected, actual, ordered=False)


@pytest.mark.parametrize(
    ("code", "actual_type", "value"),
    [("7", "int4", 7), ("7.00", "numeric", "7.00"), ("-0", "int4", 0), ("7e0", "float8", 7.0)],
)
def test_a_declared_text_code_cannot_match_a_number(code, actual_type, value):
    expected = table(["code"], [[code]]) | {"column_types": ["text"]}
    actual = table([{"name": "code", "type": actual_type}], [[value]])

    assert not matches(expected, actual, ordered=False)
    assert matches(expected, table([{"name": "code", "type": "varchar"}], [[code]]), ordered=False)


def test_declared_numeric_columns_compare_decimal_values_only():
    expected = table(["n"], [["007.00"], [None]]) | {"column_types": ["numeric"]}

    assert matches(expected, table([{"name": "n", "type": "numeric"}], [[None], ["7.000"]]), ordered=False)
    assert matches(expected, runner(["n"], [[7], [None]]), ordered=True)
    assert not matches(expected, table([{"name": "n", "type": "text"}], [["007.00"], [None]]), ordered=False)


def test_types_are_checked_even_when_the_result_is_empty():
    expected = table(["code"], []) | {"column_types": ["text"]}

    assert not matches(expected, runner(["code"], []), ordered=False)
    assert not matches(expected, table(["code"], []), ordered=False)
    assert matches(expected, table([{"name": "code", "type": "text"}], []), ordered=False)


def test_declared_types_are_applied_by_column_position():
    columns = [{"name": "value", "type": "text"}, {"name": "value", "type": "numeric"}]
    expected = table(["value", "value"], [["7.00", "7.00"]]) | {"column_types": ["text", None]}

    assert matches(expected, table(columns, [["7.00", "7.0"]]), ordered=True)
    assert not matches(expected, table(columns[::-1], [["7.0", "7.00"]]), ordered=True)


def test_the_internal_character_type_uses_the_runner_name():
    expected = table(["code"], [["7"]]) | {"column_types": ["text"]}
    actual = table([{"name": "code", "type": '"char"'}], [["7"]])

    assert matches(expected, actual, ordered=False)


def sqlite_runner(columns, rows):
    return {"columns": [{"name": c, "type": ""} for c in columns], "rows": rows}


def test_sqlite_untyped_columns_compare_floats_integers_and_zero_padded_codes():
    expected = table(["avg_score", "whole", "code"], [["3.50", "7", "007"]])

    assert matches(expected, sqlite_runner(["avg_score", "whole", "code"], [[3.5, 7, "007"]]), ordered=False)
    assert matches(expected, sqlite_runner(["avg_score", "whole", "code"], [[3.5, 7.0, "007"]]), ordered=False)
    assert not matches(expected, sqlite_runner(["avg_score", "whole", "code"], [[3.5, 7, 7]]), ordered=False)
    assert not matches(expected, sqlite_runner(["avg_score", "whole", "code"], [[3.5, 7, "7"]]), ordered=False)


def test_sqlite_declared_numeric_and_text_types_check_cell_storage_classes():
    numeric = table(["n"], [["7.50"], [None]]) | {"column_types": ["numeric"]}
    assert matches(numeric, sqlite_runner(["n"], [[7.5], [None]]), ordered=True)
    assert not matches(numeric, sqlite_runner(["n"], [[7], [None]]), ordered=False)
    assert matches(table(["n"], [["7.00"]]) | {"column_types": ["numeric"]}, sqlite_runner(["n"], [[7]]), ordered=True)
    assert not matches(numeric, sqlite_runner(["n"], [["7.50"], [None]]), ordered=True)

    text = table(["code"], [["7"], [None]]) | {"column_types": ["text"]}
    assert matches(text, sqlite_runner(["code"], [["7"], [None]]), ordered=True)
    assert not matches(text, sqlite_runner(["code"], [[7], [None]]), ordered=True)
    assert not matches(text, sqlite_runner(["code"], [[7.0], [None]]), ordered=True)
