from collections import Counter
from decimal import Decimal, InvalidOperation

_NUMERIC_TYPES = {"int2", "int4", "int8", "oid", "float4", "float8", "numeric"}
_TEXT_TYPES = {"text", "varchar", "bpchar", "name", '"char"'}
_COLUMN_TYPES = {"numeric": _NUMERIC_TYPES, "text": _TEXT_TYPES}


def matches(expected, actual, ordered):
    """Сравнение результата запроса с эталоном: столбцы по порядку, строки как набор с дубликатами или по порядку."""
    columns = actual["columns"]
    if list(expected["columns"]) != [_name(c) for c in columns]:
        return False

    types = expected.get("column_types", [None] * len(columns))
    modes, actual_modes = {}, {}
    for i, (kind, column) in enumerate(zip(types, columns, strict=True)):
        actual_type = column.get("type") if isinstance(column, dict) else None
        if kind is not None and actual_type != "" and actual_type not in _COLUMN_TYPES[kind]:
            return False
        # У опубликованных эталонов без типа и у безтиповых столбцов SQLite сохраняются числовые правила
        mode = kind or ("legacy_numeric" if actual_type in (None, "") or actual_type in _NUMERIC_TYPES else None)
        modes[i] = mode
        actual_modes[i] = "cell_numeric" if kind == "numeric" and actual_type == "" else mode

    want = [_row(r, modes) for r in expected["rows"]]
    got = [_row(r, actual_modes) for r in actual["rows"]]
    return want == got if ordered else Counter(want) == Counter(got)


def _name(column):
    return column["name"] if isinstance(column, dict) else column


def _row(row, modes):
    return tuple(_cell(value, modes.get(i)) for i, value in enumerate(row))


def _cell(value, mode):
    if value is None:
        return ("null",)
    if mode == "text":
        return ("str", value) if isinstance(value, str) else ("invalid",)
    if mode == "cell_numeric":
        if isinstance(value, bool) or not isinstance(value, int | float):
            return ("invalid",)
        return ("num", decimal_value(value))
    if mode == "numeric":
        return ("num", decimal_value(value))
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return _legacy_number(str(value)) or ("str", str(value))
    if isinstance(value, str) and mode == "legacy_numeric":
        return _legacy_number(value) or ("str", value)
    return ("str", str(value))


def _legacy_number(text):
    unsigned = text.removeprefix("-")
    if text.startswith("+") or (unsigned.startswith("0") and unsigned[1:2].isdigit()):
        return None
    number = decimal_value(text)
    return ("num", number) if number is not None else None


def decimal_value(value):
    """Конечное десятичное значение в формате эталона или runner."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    text = str(value)
    if not text or not text.isascii() or text != text.strip() or "_" in text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None
