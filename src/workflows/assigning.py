"""Задания, версии и критерии из браузера (WORK-M1A-027); права проверяют команды и запросы модулей."""

import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction

from modules.assessment import commands as assessment
from modules.assessment import queries as criteria_queries
from modules.assignments import commands, queries
from modules.assignments.contracts import GRADED
from modules.assignments.exceptions import Conflict, ValidationError, VersionConflict
from modules.courses import queries as courses
from modules.environments import queries as environments
from modules.environments.contracts import CHECK_PASSED
from modules.knowledge import queries as knowledge

# вместе с условием должно помещаться в предел тела запроса nginx в 1 МБ
CRITERIA_LIMIT = 500_000


def list_page(actor, course):
    items = queries.list_assignments(actor, course)
    series = queries.list_series(actor, course)
    return {"course": courses.get_course(actor, course), "items": items, "series": series}


def add_series(actor, course, title):
    # повторная отправка формы не должна плодить одинаковые серии
    if all(item.title != title.strip() for item in queries.list_series(actor, course)):
        commands.create_series(actor, course, title)


def form_page(actor, course=None, assignment=None):
    if assignment is None:
        source, series = None, queries.list_series(actor, course)
        form = dict.fromkeys(
            ("slug", "series", "position", "statement", "template", "max_score", "max_attempts"), ""
        ) | {"kind": GRADED, "expected_number": "0"}
    else:
        source, series = queries.version_source(actor, assignment), ()
        course = source.course_uuid
        form = {
            "statement": source.statement,
            "template": str(source.template_uuid or ""),
            "max_score": str(source.max_score or ""),
            "max_attempts": str(source.max_attempts or ""),
            "expected_number": str(source.number),
        }
    version = source.version_uuid if source else None
    return {
        "course": courses.get_course(actor, course),
        "source": source,
        "series": series,
        "templates": [t for t in environments.list_templates(actor) if t.status == CHECK_PASSED],
        "criteria": criteria_queries.published_criteria(actor, version) if version else (),
        "form": form,
    }


def preview(actor, statement):
    title, html = knowledge.preview(actor, statement)
    return {"title": title, "html": html}


def publish(actor, page, upload, manual):
    """Задание, версия и критерии одной транзакцией: половины задания не остаётся."""
    data = _criteria(upload)
    if page["criteria"] and data is None and not manual:
        raise ValidationError(
            "прошлая версия проверялась автоматически: приложите файл критериев или отметьте ручную проверку"
        )
    values = _values(page)
    if page["source"]:
        return _new_version(actor, page, values, data)
    return _new_assignment(actor, page, values, data)


def _new_assignment(actor, page, values, data):
    form, course = page["form"], page["course"].uuid
    series = _uuid(form["series"], "серия") if form["series"] else None
    position = _number(form["position"], "позиция в серии: целое число") if form["position"] else None
    try:
        with transaction.atomic():
            item = commands.create_assignment(actor, course, series, position, form["slug"], form["kind"])
            _version(actor, item.uuid, values, data, 0)
        return item.uuid
    except Conflict:
        placed = (form["slug"], form["kind"], position)
        for item in queries.list_assignments(actor, course):
            if (item.slug, item.kind, item.series_position) == placed and _same(actor, item.uuid, values, data):
                return item.uuid
        raise


def _new_version(actor, page, values, data):
    assignment = page["source"].assignment_uuid
    expected = _number(page["form"]["expected_number"], "форма устарела, откройте страницу заново")
    try:
        with transaction.atomic():
            _version(actor, assignment, values, data, expected)
    except VersionConflict:
        if not _same(actor, assignment, values, data):
            raise
    return assignment


def _version(actor, assignment, values, data, expected):
    statement, template, max_score, max_attempts = values
    version = commands.publish_version(
        actor, assignment, statement, template.engine, template.uuid, max_score, max_attempts, expected
    )
    if data is not None:
        assessment.publish_criteria(actor, version.uuid, *data)


def _same(actor, assignment, values, data):
    """Та же форма уже опубликована: двойная отправка не ошибка."""
    source = queries.version_source(actor, assignment)
    statement, template, max_score, max_attempts = values
    return (
        source.version_uuid is not None
        and (source.statement, source.template_uuid) == (statement.strip(), template.uuid)
        and (source.max_score, source.max_attempts) == (max_score, max_attempts)
        and criteria_queries.same_criteria(actor, source.version_uuid, *(data or (None, None, None)))
    )


def _values(page):
    form = page["form"]
    template = next((t for t in page["templates"] if str(t.uuid) == form["template"]), None)
    if template is None:
        raise ValidationError("выберите проверенный шаблон базы")
    return (
        form["statement"],
        template,
        _score(form["max_score"]),
        _number(form["max_attempts"], "число попыток: целое число"),
    )


def _score(text):
    try:
        score = Decimal(text.strip().replace(",", ".")) if len(text) < 20 else None
    except InvalidOperation:
        score = None
    if score is None or not score.is_finite():
        raise ValidationError("максимальный балл: число")
    return score


def _number(text, message):
    if not (text.isascii() and text.isdigit() and len(text) < 6):
        raise ValidationError(message)
    return int(text)


def _uuid(text, name):
    try:
        return UUID(text)
    except ValueError:
        raise ValidationError(f"{name}: неизвестное значение") from None


def _criteria(upload):
    """(criteria, tests, options) из файла или None, если файла нет."""
    if upload is None:
        return None
    if upload.size > CRITERIA_LIMIT:
        raise ValidationError("файл критериев больше 500 КБ")
    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("файл критериев должен быть в UTF-8") from None
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=_no_constant)
    except (ValueError, RecursionError) as err:
        line = f", строка {err.lineno}" if isinstance(err, json.JSONDecodeError) else ""
        raise ValidationError(f"файл критериев: не JSON{line}") from None
    if not isinstance(data, dict) or not {"criteria", "tests"} <= data.keys() <= {"criteria", "tests", "options"}:
        raise ValidationError("файл критериев: объект с полями criteria и tests, необязательное options")
    return data["criteria"], data["tests"], data.get("options", {})


def _no_constant(value):
    raise ValueError(value)
