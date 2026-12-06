import ast
import sys
from pathlib import Path

import yaml

PUBLIC = {"contracts", "commands", "queries", "exceptions"}


def resolve(node, package):
    """Модуль из from-импорта; относительный разворачивается от package."""
    base = package[: len(package) - node.level + 1] if node.level else []
    return base + (node.module.split(".") if node.module else [])


def targets(tree, package):
    """Полные имена всего импортируемого."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".") for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield from ([*resolve(node, package), a.name] for a in node.names)


def dotted(node):
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute) and (base := dotted(node.value)):
        return [*base, node.attr]
    return None


def foreign_public(owner, parts):
    return len(parts) >= 3 and parts[0] == "modules" and parts[1] != owner and parts[2] in PUBLIC


def aliases(tree, package, owner):
    """Локальные имена, под которыми импортированы чужие публичные части."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found[(a.asname,) if a.asname else tuple(a.name.split("."))] = a.name.split(".")
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                found[(a.asname or a.name,)] = [*resolve(node, package), a.name]
    return {local: parts for local, parts in found.items() if len(parts) == 3 and foreign_public(owner, parts)}


def accessed(tree, package, owner):
    """Атрибуты чужих публичных частей, взятые через имя модуля."""
    known = aliases(tree, package, owner)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (chain := dotted(node)):
            for local, parts in known.items():
                if len(chain) > len(local) and tuple(chain[: len(local)]) == local:
                    yield [*parts, chain[len(local)]]


def exported(src, module, part):
    """Имена, которые часть модуля вправе отдавать; None, если файла нет."""
    base = src / "modules" / module / part
    f = base.with_suffix(".py") if base.with_suffix(".py").is_file() else base / "__init__.py"
    if not f.is_file():
        return None
    own = [["modules", module, "contracts"], ["modules", module, "exceptions"]]
    names = set()
    for node in ast.parse(f.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            assigned = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in assigned if isinstance(t, ast.Name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            source = resolve(node, ["modules", module])
            if source[0] == "shared" or source[:3] in own:
                names.update(a.asname or a.name for a in node.names)
    return names


def reexport(src, owner, parts):
    if len(parts) < 4 or not foreign_public(owner, parts):
        return None
    names = exported(src, parts[1], parts[2])
    if names is None or parts[3] in names:
        return None
    return f"internal import {'.'.join(parts[:4])}"


# workflow вызывает публичный слой любых модулей, поэтому DAG зависимостей к нему не применяется
GLUE = {"config", "workflows"}


def violation(owner, parts, deps):
    if parts[0] == "workflows" and owner not in GLUE:
        return "modules must not import workflows"
    if parts[0] != "modules":
        return None
    target = parts[1] if len(parts) > 1 else None
    if target == owner:
        return None
    if target in deps and owner not in GLUE and target not in deps.get(owner, []):
        return f"{owner} must not depend on {target}"
    public = PUBLIC | {"urls"} if owner == "config" else PUBLIC
    if len(parts) < 3 or parts[2] not in public:
        return f"internal import {'.'.join(parts[:3])}"
    return None


def check_file(src, f, deps):
    rel = f.relative_to(src).parts
    owner = rel[1] if rel[0] == "modules" and len(rel) > 2 else rel[0]
    tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
    package = list(rel[:-1])
    used = [*targets(tree, package), *accessed(tree, package, owner)]
    found = (violation(owner, parts, deps) or reexport(src, owner, parts) for parts in used)
    path = f.relative_to(src.parent).as_posix()
    return [f"arch: {path}: {msg}" for msg in dict.fromkeys(filter(None, found))]


def run(root):
    """Возвращает нарушения границ модулей в src/."""
    text = (root / "docs/02-architecture/dependencies.yaml").read_text(encoding="utf-8")
    deps = yaml.safe_load(text)["sync"]
    src = root / "src"
    dirs = sorted(d for d in (src / "modules").glob("*") if d.is_dir() and d.name != "__pycache__")
    errors = [f"arch: src/modules/{d.name}: not in dependencies.yaml" for d in dirs if d.name not in deps]
    for f in sorted(src.rglob("*.py")):
        errors += check_file(src, f, deps)
    return errors


def main():
    errors = run(Path(__file__).resolve().parents[1])
    print("\n".join(errors) if errors else "arch: ok")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
