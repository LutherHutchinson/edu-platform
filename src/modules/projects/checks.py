import unicodedata
from datetime import datetime
from uuid import UUID

from modules.projects.contracts import DUE_MAX, DUE_MIN, MAX_POSITION
from modules.projects.exceptions import ValidationError

# буквы и знаки, которые рисуются пустыми: название из них выглядит как пустое
BLANKS = set("\u115f\u1160\u17b4\u17b5\u180e\u2800\u3164\uffa0")


def text(name, value, limit):
    value = unicodedata.normalize("NFC", value).strip() if isinstance(value, str) else ""
    visible = [c for c in value if c not in BLANKS and not c.isspace()]
    if not visible or len(value) > limit or not value.isprintable():
        raise ValidationError(f"{name}: от 1 до {limit} печатных знаков")
    return value


def note(value, limit):
    """Заметка может быть пустой и многострочной; переводы строк приводятся к \\n."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("заметка: текст")
    value = unicodedata.normalize("NFC", value).replace("\r\n", "\n").strip()
    if len(value) > limit or not value.replace("\n", "").replace("\t", "").isprintable():
        raise ValidationError(f"заметка: до {limit} печатных знаков")
    return value


def uuid(value):
    if not isinstance(value, UUID):
        raise ValidationError("идентификатор должен быть UUID")
    return value


def position(value):
    if type(value) is not int or not 1 <= value <= MAX_POSITION:
        raise ValidationError(f"порядок этапа: целое число от 1 до {MAX_POSITION}")
    return value


def due(value):
    if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
        raise ValidationError("срок этапа: дата и время с часовым поясом")
    if value is not None and not DUE_MIN <= value <= DUE_MAX:
        raise ValidationError("срок этапа: между 2000 и 2100 годом")
    return value
