import dataclasses
import inspect
import re
from importlib import import_module

import pytest
from helpers import ROOT

from shared.actor import ActorContext, Role

CONTRACTS = ROOT / "docs/02-architecture/contracts"


def documented(module):
    """Команды и запросы из таблицы модуля: имя и параметры."""
    text = "".join(f.read_text(encoding="utf-8") for f in sorted(CONTRACTS.glob("*.md")))
    section = re.search(rf"(?ms)^## {module}$(.*?)(?=^## |\Z)", text).group(1)
    return {name: re.findall(r"\w+", args) for name, args in re.findall(r"(?m)^\| (\w+)\(([^)]*)\) \|", section)}


def implemented(module):
    found = {}
    for part in ("commands", "queries"):
        mod = import_module(f"modules.{module}.{part}")
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn.__module__ == mod.__name__ and not name.startswith("_"):
                found[name] = list(inspect.signature(fn).parameters)
    return found


@pytest.mark.parametrize("module", ["audit"])
def test_signatures_match_contract(module):
    # контекст получает каждая команда, в таблице он указан не везде
    expected = {name: args if args[:1] == ["actor"] else ["actor", *args] for name, args in documented(module).items()}

    assert implemented(module) == expected


@pytest.mark.parametrize("module", ["audit"])
def test_dtos_are_immutable(module):
    mod = import_module(f"modules.{module}.contracts")
    dtos = [c for _, c in inspect.getmembers(mod, inspect.isclass) if c.__module__ == mod.__name__]

    assert dtos
    for cls in [*dtos, ActorContext, Role]:
        assert dataclasses.is_dataclass(cls) and cls.__dataclass_params__.frozen, cls.__name__
