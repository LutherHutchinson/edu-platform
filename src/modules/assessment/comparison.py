from collections import Counter
from decimal import Decimal, InvalidOperation

_NUMERIC_TYPES = {"int2", "int4", "int8", "oid", "float4", "float8", "numeric"}


def matches(expected, actual, ordered):
    """Сравнение результата запроса с эталоном: столбцы по порядку, строки как набор с дубликатами или по порядку."""
    columns = actual["columns"]
    if list(expected["columns"]) != [_name(c) for c in columns]:
        return False
    numeric = {i for i, column in enumerate(columns) if _numeric(column)}
    want = [_row(r, numeric) for r in expected["rows"]]
    got = [_row(r, numeric) for r in actual["rows"]]
    return want == got if ordered else Counter(want) == Counter(got)


def _name(column):
    return column["name"] if isinstance(column, dict) else column


def _numeric(column):
    kind = column.get("type") if isinstance(column, dict) else None
    return kind is None or kind in _NUMERIC_TYPES


def _row(row, numeric):
    return tuple(_cell(value, i in numeric) for i, value in enumerate(row))


def _cell(value, numeric):
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return _number(value) or ("str", str(value))
    if isinstance(value, str):
        # Runner передаёт numeric строкой, но ведущие нули в текстовых столбцах значимы
        return (_number(value) if numeric else None) or ("str", value)
    return ("str", str(value))


def _number(value):
    text = str(value)
    if not text or not text.isascii() or text != text.strip() or text[0] == "+":
        return None
    unsigned = text.removeprefix("-")
    # Эталон хранит и числа, и коды строками, у кодов лишний ноль значим даже после cast
    if unsigned.startswith("0") and unsigned[1:2].isdigit():
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return ("num", number) if number.is_finite() and "_" not in text else None
