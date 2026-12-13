"""Доступность, сроки и политика опоздания потока из браузера (WORK-M1A-027); время вводится и видно в UTC."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from django.utils import timezone

from modules.assignments import commands as assignment_commands
from modules.assignments import queries as assignments
from modules.assignments.exceptions import VersionConflict as PolicyConflict
from modules.courses import commands, queries
from modules.courses.contracts import DeadlineScope, Target
from modules.courses.exceptions import VersionConflict
from modules.knowledge import queries as knowledge
from shared.errors import Forbidden, NotFound, ValidationError

POLICY_FIELDS = {"deduction": ("percent_per_day", "max_penalty"), "cap": ("cap_percent",), "manual": ()}


def page(actor, offering, group_text):
    found = next((o for o in queries.teaching_offerings(actor) if o.uuid == offering), None)
    if found is None:
        raise NotFound("offering not found")
    groups = {str(g.uuid): g for g in found.groups}
    group = groups.get(group_text or next(iter(groups), ""))
    if group is None:
        raise NotFound("group not found")
    rules, deadlines = queries.offering_content_rules(actor, offering, group.uuid)
    try:
        policies, whole = assignments.late_policies(actor, offering), True
    except Forbidden:
        policies, whole = {}, False
    now = timezone.now()
    titles = _titles(actor, offering)
    items = {
        kind: [
            {
                "uuid": uuid,
                "title": title,
                "rule": rules.get((kind, uuid)),
                "state": _state(rules.get((kind, uuid)), now),
            }
            for uuid, title in sorted(titles[kind].items(), key=lambda pair: pair[1].casefold())
        ]
        for kind in titles
    }
    for item in items["assignment"]:
        item |= {"deadline": deadlines.get(item["uuid"]), "policy": _policy(policies.get(item["uuid"]))}
    return {
        "offering": found,
        "group": group,
        "whole": whole,
        "lectures": items["lecture"],
        "assignments": items["assignment"],
    }


def set_access(actor, offering, form):
    group = _uuid(form["group"])
    rules, _ = queries.offering_content_rules(actor, offering, group)
    kind = form["kind"]
    target = Target(kind, _target(actor, offering, kind, form["target"]))
    opens, closes = _moment(form["opens_at"]), _moment(form["closes_at"])
    try:
        commands.set_availability(actor, offering, group, target, opens, closes, _number(form["expected_version"]))
    except VersionConflict:
        rules, _ = queries.offering_content_rules(actor, offering, group)
        current = rules.get((kind, target.uuid))
        # повтор той же формы: значения уже сохранены
        if current is None or (current.opens_at, current.closes_at) != (opens, closes):
            raise


def set_deadline(actor, offering, form):
    group = _uuid(form["group"])
    queries.offering_content_rules(actor, offering, group)
    assignment = _target(actor, offering, "assignment", form["target"])
    due = _moment(form["due_at"])
    cutoff = _moment(form["cutoff_at"]) if form["cutoff_at"] else None
    scope = DeadlineScope(offering, group)
    number = _number(form["expected_number"])
    try:
        commands.set_deadline(actor, scope, assignment, due, cutoff, form["reason"], number)
    except VersionConflict:
        _, deadlines = queries.offering_content_rules(actor, offering, group)
        current = deadlines.get(assignment)
        if current is None or (current.due_at, current.cutoff_at) != (due, cutoff):
            raise


def set_late_policy(actor, offering, form):
    assignments.late_policies(actor, offering)
    assignment = _target(actor, offering, "assignment", form["target"])
    mode = form["mode"]
    params = {name: _percent(form[name]) for name in POLICY_FIELDS.get(mode, ())}
    number = _number(form["expected_number"])
    try:
        assignment_commands.set_late_policy(actor, offering, assignment, mode, params, number)
    except PolicyConflict:
        current = assignments.late_policies(actor, offering).get(assignment)
        if current is None or current.mode != mode or any(getattr(current, k) != v for k, v in params.items()):
            raise


def _titles(actor, offering):
    course = queries.course_of(actor, offering)
    return {
        "lecture": knowledge.lecture_titles(actor, course),
        "assignment": assignments.assignment_titles(actor, course),
    }


def _target(actor, offering, kind, text):
    uuid = _uuid(text)
    # команды сроков не знают о курсе, чужую цель отсекает склейка
    if uuid not in _titles(actor, offering).get(kind, {}):
        raise NotFound("target not found")
    return uuid


def _state(rule, now):
    if rule is None:
        return {"open": False, "text": "закрыто", "at": None}
    if now < rule.opens_at:
        return {"open": False, "text": "откроется", "at": rule.opens_at}
    if now < rule.closes_at:
        return {"open": True, "text": "открыто до", "at": rule.closes_at}
    return {"open": False, "text": "закрылось", "at": rule.closes_at}


def _policy(ref):
    if ref is None:
        return {"mode": "deduction", "number": ""}
    values = {name: getattr(ref, name) for name in ("percent_per_day", "max_penalty", "cap_percent")}
    # строками, чтобы локализация не подставила запятую в value поля
    return {"mode": ref.mode, "number": ref.number} | {k: "" if v is None else str(v) for k, v in values.items()}


def _uuid(text):
    try:
        return UUID(text)
    except ValueError:
        raise ValidationError("форма устарела, откройте страницу заново") from None


def _number(text):
    if not text:
        return None
    if not (text.isdecimal() and len(text) < 10):
        raise ValidationError("форма устарела, откройте страницу заново")
    return int(text)


def _moment(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
    except ValueError:
        raise ValidationError("укажите дату и время") from None


def _percent(text):
    try:
        return Decimal(text.strip().replace(",", "."))
    except ArithmeticError:
        raise ValidationError("проценты: число от 0 до 100") from None
