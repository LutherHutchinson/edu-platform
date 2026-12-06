import dataclasses
import inspect
import re
from importlib import import_module

import pytest
from helpers import ROOT

from shared.actor import ActorContext, Role

CONTRACTS = ROOT / "docs/02-architecture/contracts"
# сброс пароля вне WORK-M0-009, перевод вне WORK-M1A-006
DEFERRED = {
    # environments: снимки и архивация в следующих задачах
    "snapshot",
    "create_check_copy",
    "archive_idle",
    "check_quota",
    "save_script",
    # execution: команды появляются срезами WORK-M1A-013
    "has_open_transaction",
    # assignments: срезы 2 и 3 WORK-M1A-010, остальное в WORK-M1A-009 и далее
    "accept_submit",
    "complete_submit",
    "fail_submit",
    "can_review",
    "get_submission",
    # knowledge: чтение во втором срезе WORK-M1A-014
    "get_lecture",
    "get_article",
}
# сам строит контекст, поэтому его не получает
BUILDS_ACTOR = {"get_actor"}
# реестры operations заполняются при старте процесса, пользовательского контекста там нет
NO_ACTOR = {"operations": {"register", "subscribe"}}


def documented(module):
    """Команды и запросы из таблицы модуля: имя и параметры."""
    text = "".join(f.read_text(encoding="utf-8") for f in sorted(CONTRACTS.glob("*.md")))
    section = re.search(rf"(?ms)^## {module}$(.*?)(?=^## |\Z)", text).group(1)
    rows = re.findall(r"(?m)^\| ([\w /]+)\(([^)]*)\) \|", section)
    return {
        name: re.findall(r"\w+", args) for names, args in rows for name in names.split(" / ") if name not in DEFERRED
    }


def implemented(module):
    found = {}
    for part in ("commands", "queries"):
        try:
            mod = import_module(f"modules.{module}.{part}")
        except ModuleNotFoundError:
            # у operations запросов нет
            continue
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn.__module__ == mod.__name__ and not name.startswith("_"):
                found[name] = list(inspect.signature(fn).parameters)
    return found


@pytest.mark.parametrize(
    "module",
    [
        "audit",
        "identity",
        "academic_structure",
        "courses",
        "operations",
        "environments",
        "execution",
        "assignments",
        "knowledge",
    ],
)
def test_signatures_match_contract(module):
    # контекст получает каждая команда, в таблице он указан не везде
    expected = {
        name: args if args[:1] == ["actor"] or name in BUILDS_ACTOR | NO_ACTOR.get(module, set()) else ["actor", *args]
        for name, args in documented(module).items()
    }

    assert implemented(module) == expected


@pytest.mark.parametrize("module", ["audit", "identity", "academic_structure", "courses", "operations", "environments"])
def test_dtos_are_immutable(module):
    mod = import_module(f"modules.{module}.contracts")
    dtos = [c for _, c in inspect.getmembers(mod, inspect.isclass) if c.__module__ == mod.__name__]

    assert dtos
    for cls in [*dtos, ActorContext, Role]:
        assert dataclasses.is_dataclass(cls) and cls.__dataclass_params__.frozen, cls.__name__
