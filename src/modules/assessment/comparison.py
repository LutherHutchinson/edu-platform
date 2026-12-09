from collections import Counter
from decimal import Decimal, InvalidOperation


def matches(expected, actual, ordered):
    """Сравнение результата запроса с эталоном: столбцы по порядку, строки как набор с дубликатами или по порядку."""
    if list(expected["columns"]) != [_name(c) for c in actual["columns"]]:
        return False
    want = [_row(r) for r in expected["rows"]]
    got = [_row(r) for r in actual["rows"]]
    return want == got if ordered else Counter(want) == Counter(got)


def _name(column):
    return column["name"] if isinstance(column, dict) else column


def _row(row):
    return tuple(_cell(c) for c in row)


def _cell(value):
    """Числа от runner приходят строкой, эталон может быть целым: сравниваются как Decimal."""
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return _number(value) or ("str", str(value))
    if isinstance(value, str):
        return _number(value) or ("str", value)
    return ("str", str(value))


def _number(value):
    text = str(value)
    if text != text.strip() or not text or text[0] == "+":
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return ("num", number) if number.is_finite() and "_" not in text else None
