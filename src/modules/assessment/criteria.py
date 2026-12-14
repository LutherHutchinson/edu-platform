import hashlib
import json
import re
from decimal import Decimal

from modules.assessment.comparison import decimal_value
from modules.assessment.exceptions import ValidationError

KEY = re.compile(r"[a-z0-9_-]{1,64}")
MAX_CRITERIA = 50
MAX_ROWS = 10_000
MAX_WEIGHT = Decimal(10_000)
TITLE_LIMIT = 200
QUERY_LIMIT = 100_000
REASON_LIMIT = 2000
MESSAGE_LIMIT = 2000
FAILURE_KIND = re.compile(r"[a-z0-9_]{1,50}")
CENT = Decimal("0.01")


def check_criteria(criteria):
    """Публичная часть: ключ, вес и название; вес хранится строкой, чтобы не терять знаки."""
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= MAX_CRITERIA:
        raise ValidationError(f"критерии: список от 1 до {MAX_CRITERIA}")
    out = [_criterion(item) for item in criteria]
    if len({c["key"] for c in out}) != len(out):
        raise ValidationError("ключи критериев не должны повторяться")
    return out


def check_tests(tests, keys):
    if not isinstance(tests, dict) or set(tests) != set(keys):
        raise ValidationError("тесты: ровно по одному на каждый критерий")
    return {key: _test(tests[key]) for key in sorted(tests)}


def check_options(options):
    if not isinstance(options, dict) or not set(options) <= {"ordered"}:
        raise ValidationError("options: допустим только ordered")
    ordered = options.get("ordered", False)
    if not isinstance(ordered, bool):
        raise ValidationError("ordered: true или false")
    return {"ordered": ordered}


def checksum(criteria, tests, options):
    text = json.dumps([criteria, tests, options], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def check_reason(reason):
    # из Word и мессенджеров приходят неразрывные пробелы и табы
    value = " ".join(reason.split()) if isinstance(reason, str) else ""
    if not value or len(value) > REASON_LIMIT or not _clean(value) or not value.isprintable():
        raise ValidationError(f"причина: от 1 до {REASON_LIMIT} знаков")
    return value


def check_score(score, max_score):
    if not isinstance(score, Decimal) or not score.is_finite():
        raise ValidationError("балл: Decimal")
    if not 0 <= score <= max_score or score != score.quantize(CENT):
        raise ValidationError("балл: от нуля до максимума задания с двумя знаками")
    return score


def _criterion(item):
    if not isinstance(item, dict) or set(item) != {"key", "weight", "title"}:
        raise ValidationError("критерий: key, weight, title")
    key, title = item["key"], item["title"]
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValidationError("key: строчные латинские буквы, цифры, дефис и подчёркивание, до 64 знаков")
    title = title.strip() if isinstance(title, str) else ""
    if not title or len(title) > TITLE_LIMIT or not title.isprintable() or not _clean(title):
        raise ValidationError(f"title: от 1 до {TITLE_LIMIT} знаков")
    return {"key": key, "weight": str(_weight(item["weight"])), "title": title}


def _weight(value):
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):
        raise ValidationError("weight: число")
    try:
        weight = Decimal(value)
    except ArithmeticError:
        raise ValidationError("weight: число") from None
    if not weight.is_finite() or not 0 < weight <= MAX_WEIGHT or weight != weight.quantize(CENT):
        raise ValidationError("weight: больше нуля, не больше 10000, два знака")
    return weight


def _test(item):
    if not isinstance(item, dict) or set(item) != {"query", "expected"}:
        raise ValidationError("тест: query и expected")
    query = item["query"]
    if not isinstance(query, str) or not query.strip() or len(query) > QUERY_LIMIT or not _clean(query):
        raise ValidationError("query: непустой текст без нулевых символов")
    return {"query": query, "expected": _expected(item["expected"])}


def _expected(expected):
    if not isinstance(expected, dict) or not {"columns", "rows"} <= expected.keys() <= {
        "columns",
        "rows",
        "column_types",
    }:
        raise ValidationError("expected: columns, rows и необязательный column_types")
    columns, rows = expected["columns"], expected["rows"]
    if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c and _clean(c) for c in columns):
        raise ValidationError("columns: непустой список имён")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValidationError(f"rows: список до {MAX_ROWS} строк")
    types = expected.get("column_types", [None] * len(columns))
    if (
        not isinstance(types, list)
        or len(types) != len(columns)
        or any(t not in (None, "text", "numeric") for t in types)
    ):
        raise ValidationError("column_types: по одному null, text или numeric на столбец")
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns) or not all(_cell(c) for c in row):
            raise ValidationError("rows: каждая строка по числу столбцов, значения null, bool, целые или строки")
        for kind, value in zip(types, row, strict=True):
            if value is None:
                continue
            if (kind == "text" and not isinstance(value, str)) or (kind == "numeric" and decimal_value(value) is None):
                raise ValidationError("rows: значение не соответствует column_types")
    return expected.copy()


def _cell(value):
    return value is None or isinstance(value, bool | int) or (isinstance(value, str) and _clean(value))


def _clean(text):
    """Без нулевых символов и непарных суррогатов: они ломают запись в PostgreSQL."""
    if "\x00" in text:
        return False
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def check_outcomes(outcomes, keys):
    """Исходы по критериям закреплённой версии: passed, timeout (только у проваленного) и публичное сообщение."""
    if not isinstance(outcomes, dict) or set(outcomes) != set(keys):
        raise ValidationError("исходы: ровно по одному на каждый критерий версии")
    return {key: _outcome(outcomes[key]) for key in keys}


def check_failure_kind(kind):
    if not isinstance(kind, str) or not FAILURE_KIND.fullmatch(kind):
        raise ValidationError("kind: строчные латинские буквы, цифры и подчёркивание, до 50 знаков")
    return kind


def _outcome(item):
    if not isinstance(item, dict) or set(item) != {"passed", "timeout", "message"}:
        raise ValidationError("исход: passed, timeout, message")
    passed, timeout, message = item["passed"], item["timeout"], item["message"]
    if type(passed) is not bool or type(timeout) is not bool or (passed and timeout):
        raise ValidationError("passed и timeout: bool, превышение лимита не бывает у выполненного критерия")
    if not isinstance(message, str) or len(message) > MESSAGE_LIMIT or not _clean(message):
        raise ValidationError(f"message: строка до {MESSAGE_LIMIT} знаков без нулевых символов")
    return {"passed": passed, "timeout": timeout, "message": message}
