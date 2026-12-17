from datetime import datetime

from modules.projects.contracts import MAX_POSITION
from modules.projects.exceptions import ValidationError


def text(name, value, limit):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > limit or not value.isprintable():
        raise ValidationError(f"{name}: от 1 до {limit} печатных знаков")
    return value


def position(value):
    if type(value) is not int or not 1 <= value <= MAX_POSITION:
        raise ValidationError(f"порядок этапа: целое число от 1 до {MAX_POSITION}")
    return value


def due(value):
    if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
        raise ValidationError("срок этапа: дата и время с часовым поясом")
    return value
