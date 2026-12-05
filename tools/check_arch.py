import ast
import sys
from pathlib import Path

import yaml

PUBLIC = {"contracts", "commands", "queries", "exceptions"}


def targets(tree, package):
    """Полные имена всего импортируемого; относительные импорты разворачиваются от package."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".") for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            base += node.module.split(".") if node.module else []
            yield from ([*base, a.name] for a in node.names)


def violation(owner, parts, deps):
    if parts[0] != "modules":
        return None
    target = parts[1] if len(parts) > 1 else None
    if target == owner:
        return None
    if target in deps and owner != "config" and target not in deps.get(owner, []):
        return f"{owner} must not depend on {target}"
    public = PUBLIC | {"urls"} if owner == "config" else PUBLIC
    if len(parts) < 3 or parts[2] not in public:
        return f"internal import {'.'.join(parts[:3])}"
    return None


def check_file(src, f, deps):
    rel = f.relative_to(src).parts
    owner = rel[1] if rel[0] == "modules" and len(rel) > 2 else rel[0]
    tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
    found = (violation(owner, parts, deps) for parts in targets(tree, list(rel[:-1])))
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
