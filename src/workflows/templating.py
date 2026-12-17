"""Шаблоны учебной базы из браузера (WORK-M1A-027); права проверяют команды и запросы environments."""

from modules.environments import commands, queries
from modules.environments.contracts import CHECK_QUEUED, POSTGRESQL


def list_page(actor):
    items = queries.list_templates(actor)
    return {
        "items": items,
        "checking": any(item.status == CHECK_QUEUED for item in items),
        "can_edit": actor.has_role("content"),
    }


def create(actor, title, script, engine=POSTGRESQL):
    """False, если шаблон с этим скриптом уже был и новый не создавался."""
    before = {item.uuid for item in queries.list_templates(actor)}
    return commands.create_template(actor, title, engine, script).uuid not in before


def recheck(actor, template):
    commands.check_template(actor, template)
