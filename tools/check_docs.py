import json
import re
import sys
from collections import Counter
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import yaml

from update_manifest import hashes

ARCH = "docs/02-architecture"
PRODUCT = "docs/01-product"
SKIP = {".git", ".venv", "sources"}


def load(root, path):
    return yaml.safe_load((root / path).read_text(encoding="utf-8"))


def find(root, pattern):
    return sorted(f for f in root.rglob(pattern) if not SKIP & set(f.relative_to(root).parts))


def modules(root):
    return {m["name"]: m for m in load(root, f"{ARCH}/module-registry.yaml")["modules"]}


def check_yaml(root):
    errors = []
    for f in find(root, "*.yaml"):
        try:
            yaml.safe_load(f.read_text(encoding="utf-8"))
        except yaml.YAMLError as err:
            line = " ".join(str(err).split())
            errors.append(f"yaml: {f.relative_to(root).as_posix()}: {line}")
    return errors


def check_manifest(root):
    want = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    have = hashes(root)
    errors = [f"manifest: missing {p}" for p in want.keys() - have.keys()]
    errors += [f"manifest: unlisted {p}" for p in have.keys() - want.keys()]
    errors += [f"manifest: changed {p}" for p in want.keys() & have.keys() if want[p] != have[p]]
    return sorted(errors)


def check_instructions(root):
    same = (root / "AGENTS.md").read_bytes() == (root / "CLAUDE.md").read_bytes()
    return [] if same else ["instructions: AGENTS.md and CLAUDE.md differ"]


def check_dependencies(root):
    deps = load(root, f"{ARCH}/dependencies.yaml")["sync"]
    reg = modules(root)
    errors = [f"dependencies: {m} uses unknown module {d}" for m, ds in deps.items() for d in ds if d not in deps]
    for name in sorted(deps.keys() | reg.keys()):
        listed = reg.get(name, {}).get("sync_dependencies")
        if name not in deps or listed is None or sorted(deps[name]) != sorted(listed):
            errors.append(f"dependencies: differs from registry: {name}")
    try:
        TopologicalSorter(deps).prepare()
    except CycleError as err:
        errors.append(f"dependencies: cycle {' -> '.join(err.args[1])}")
    return errors


def check_ownership(root):
    owners = load(root, f"{ARCH}/data-ownership.yaml")["owners"]
    pairs = [(e, name) for name, m in modules(root).items() for e in m.get("entities", [])]
    count = Counter(e for e, _ in pairs)
    errors = [f"ownership: {e} listed in several modules" for e, n in count.items() if n > 1]
    reg = dict(pairs)
    for e in sorted(owners.keys() | reg.keys()):
        if count[e] <= 1 and owners.get(e) != reg.get(e):
            errors.append(f"ownership: {e} registry={reg.get(e)} owners={owners.get(e)}")
    return errors


def check_foreign_keys(root):
    owners = load(root, f"{ARCH}/data-ownership.yaml")["owners"]
    deps = load(root, f"{ARCH}/dependencies.yaml")["sync"]
    errors = []
    for fk in load(root, f"{ARCH}/foreign-keys.yaml")["foreign_keys"]:
        src, dst = fk["from"].split("."), fk["to"].split(".")
        bad = [f"{m}.{e}" for m, e in (src[:2], dst) if owners.get(e) != m]
        errors += [f"foreign keys: unknown entity {x}" for x in bad]
        if not bad and dst[0] not in deps.get(src[0], []):
            errors.append(f"foreign keys: direction not allowed {fk['from']} -> {fk['to']}")
    return errors


def check_scenarios(root):
    folder = root / PRODUCT / "acceptance/m1a"
    errors, seen = [], Counter()
    for f in sorted(folder.glob("*.md")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.startswith("| AC-"):
                continue
            key = line.split("|")[1].strip()
            seen[key] += 1
            if line.count("|") != 7:
                errors.append(f"scenarios: bad columns {key}")
    errors += [f"scenarios: duplicate {k}" for k, n in seen.items() if n > 1]
    for req in load(root, f"{PRODUCT}/requirements.yaml")["requirements"]:
        if req["release"] != "M1a":
            continue
        f = folder / f"{req['id']}.md"
        if not f.is_file():
            errors.append(f"scenarios: no file for {req['id']}")
            continue
        kinds = set(re.findall(r"(?m)^\| AC-\S+ \| (\w) \|", f.read_text(encoding="utf-8")))
        errors += [f"scenarios: {req['id']} has no type {k}" for k in "PNBC" if k not in kinds]
    return errors


def check_links(root):
    errors = []
    for f in find(root, "*.md"):
        for link in re.findall(r"\]\(([^)\s]+)\)", f.read_text(encoding="utf-8")):
            path = re.sub(r"(#.*|:\d+)$", "", link)
            if path and "://" not in path and not path.startswith("mailto:") and not (f.parent / path).exists():
                errors.append(f"links: {f.relative_to(root).as_posix()} -> {link}")
    return errors


def check_json(root):
    errors = []
    for f in find(root, "*.json"):
        try:
            json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            errors.append(f"json: {f.relative_to(root).as_posix()}: {err}")
    return errors


def scenario_ids(root):
    files = (root / PRODUCT / "acceptance/m1a").glob("*.md")
    return {k for f in files for k in re.findall(r"(?m)^\| (AC-\d{3}-\d{2}) \|", f.read_text(encoding="utf-8"))}


def refs(text):
    """Разбирает ссылки вида AC-001-01, 07 в полные ID."""
    found = re.findall(r"AC-(\d{3})-(\d{2}(?:, \d{2}\b)*)", text)
    return {f"AC-{req}-{n}" for req, nums in found for n in nums.split(", ")}


def check_scenario_refs(root):
    known = scenario_ids(root)
    errors = []
    for folder in ("data-model", "contracts"):
        for f in sorted((root / ARCH / folder).glob("*.md")):
            path = f.relative_to(root).as_posix()
            errors += [f"scenario refs: {path} -> {k}" for k in sorted(refs(f.read_text(encoding="utf-8")) - known)]
    return errors


def check_coverage(root):
    files = (root / ARCH / "contracts").glob("*.md")
    used = {k for f in files for k in refs(f.read_text(encoding="utf-8"))}
    return [f"coverage: no contract for {k}" for k in sorted(scenario_ids(root) - used)]


def check_model_fields(root):
    fields = {}
    for f in (root / ARCH / "data-model").glob("*.md"):
        for name, cols in re.findall(r"(?m)^\| (\w+) \| ([^|]*)\|", f.read_text(encoding="utf-8")):
            fields[name] = set(re.findall(r"\w+", cols))
    errors = []
    for fk in load(root, f"{ARCH}/foreign-keys.yaml")["foreign_keys"]:
        _, entity, field = fk["from"].split(".")
        if field not in fields.get(entity, ()):
            errors.append(f"model: no field {fk['from']}")
    return errors


CHECKS = (
    check_manifest,
    check_instructions,
    check_dependencies,
    check_ownership,
    check_foreign_keys,
    check_scenarios,
    check_links,
    check_json,
    check_scenario_refs,
    check_coverage,
    check_model_fields,
)


def run(root):
    """Возвращает список нарушений; при битом YAML остальные проверки не запускаются."""
    return check_yaml(root) or [e for check in CHECKS for e in check(root)]


def main():
    errors = run(Path(__file__).resolve().parents[1])
    print("\n".join(errors) if errors else "docs: ok")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
