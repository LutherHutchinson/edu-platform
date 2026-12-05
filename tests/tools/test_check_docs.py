import json
from pathlib import Path

import pytest
import yaml

import check_docs as cd
from update_manifest import update

ROOT = Path(__file__).resolve().parents[2]
ARCH = "docs/02-architecture"
SCEN = "docs/01-product/acceptance/m1a/WORK-FR-001.md"
MODEL = f"{ARCH}/data-model/a.md"
CONTRACT = f"{ARCH}/contracts/a.md"


def write(root, path, data):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, str):
        data = yaml.safe_dump(data, allow_unicode=True)
    f.write_text(data, encoding="utf-8")


def rows(*ids, kinds="PNBC"):
    return "".join(f"| {i} | {k} | g | w | t | |\n" for i, k in zip(ids, kinds, strict=False))


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, "AGENTS.md", "rules\n")
    write(tmp_path, "CLAUDE.md", "rules\n")
    write(tmp_path, "sources/a.md", "old\n")
    write(tmp_path, f"{ARCH}/dependencies.yaml", {"sync": {"audit": [], "identity": ["audit"]}})
    modules = [
        {"name": "audit", "sync_dependencies": [], "entities": ["AuditEvent"]},
        {"name": "identity", "sync_dependencies": ["audit"], "entities": ["User"]},
    ]
    write(tmp_path, f"{ARCH}/module-registry.yaml", {"modules": modules})
    write(tmp_path, f"{ARCH}/data-ownership.yaml", {"owners": {"AuditEvent": "audit", "User": "identity"}})
    fk = {"from": "identity.User.log", "to": "audit.AuditEvent"}
    write(tmp_path, f"{ARCH}/foreign-keys.yaml", {"foreign_keys": [fk]})
    reqs = [{"id": "WORK-FR-001", "release": "M1a"}, {"id": "WORK-FR-002", "release": "M2"}]
    write(tmp_path, "docs/01-product/requirements.yaml", {"requirements": reqs})
    write(tmp_path, SCEN, rows("AC-001-01", "AC-001-02", "AC-001-03", "AC-001-04"))
    write(tmp_path, "README.md", "[deps](docs/02-architecture/dependencies.yaml) [web](https://example.com)\n")
    write(tmp_path, MODEL, "| User | email, log | AC-001-01 |\n")
    write(tmp_path, CONTRACT, "| cmd | AC-001-01, 02, 03, 04 |\n")
    update(tmp_path)
    return tmp_path


def test_valid_repo(repo):
    assert cd.run(repo) == []


def test_real_repo():
    assert cd.run(ROOT) == []


def test_changed_source(repo):
    write(repo, "sources/a.md", "new\n")
    assert cd.check_manifest(repo) == ["manifest: changed sources/a.md"]


def test_unlisted_and_missing_source(repo):
    (repo / "sources/a.md").rename(repo / "sources/b.md")
    assert cd.check_manifest(repo) == ["manifest: missing sources/a.md", "manifest: unlisted sources/b.md"]


def test_manifest_covers_sources_only(repo):
    assert list(json.loads((repo / "manifest.json").read_text())) == ["sources/a.md"]


def test_instructions_differ(repo):
    write(repo, "CLAUDE.md", "other\n")
    assert cd.check_instructions(repo)


def test_broken_yaml(repo):
    write(repo, "docs/bad.yaml", "a: b: c\n")
    errors = cd.run(repo)
    assert len(errors) == 1 and errors[0].startswith("yaml: docs/bad.yaml")


def test_cycle(repo):
    write(repo, f"{ARCH}/dependencies.yaml", {"sync": {"audit": ["identity"], "identity": ["audit"]}})
    assert any("cycle" in e for e in cd.check_dependencies(repo))


def test_unknown_dependency(repo):
    write(repo, f"{ARCH}/dependencies.yaml", {"sync": {"audit": [], "identity": ["nope"]}})
    assert any("unknown module nope" in e for e in cd.check_dependencies(repo))


def test_registry_mismatch(repo):
    write(repo, f"{ARCH}/dependencies.yaml", {"sync": {"audit": [], "identity": []}})
    assert any("differs from registry: identity" in e for e in cd.check_dependencies(repo))


def test_owner_mismatch(repo):
    write(repo, f"{ARCH}/data-ownership.yaml", {"owners": {"AuditEvent": "audit", "User": "audit"}})
    assert cd.check_ownership(repo) == ["ownership: User registry=identity owners=audit"]


def test_entity_with_two_modules(repo):
    f = repo / ARCH / "module-registry.yaml"
    data = yaml.safe_load(f.read_text())
    data["modules"][0]["entities"].append("User")
    write(repo, f"{ARCH}/module-registry.yaml", data)
    assert "ownership: User listed in several modules" in cd.check_ownership(repo)


@pytest.mark.parametrize(
    ("src", "dst", "msg"),
    [
        ("audit.AuditEvent.actor", "identity.User", "direction"),
        ("identity.Ghost.log", "audit.AuditEvent", "unknown entity identity.Ghost"),
    ],
)
def test_bad_foreign_key(repo, src, dst, msg):
    write(repo, f"{ARCH}/foreign-keys.yaml", {"foreign_keys": [{"from": src, "to": dst}]})
    assert any(msg in e for e in cd.check_foreign_keys(repo))


def test_duplicate_scenario(repo):
    write(repo, SCEN, rows("AC-001-01", "AC-001-02", "AC-001-03", "AC-001-01"))
    assert "scenarios: duplicate AC-001-01" in cd.check_scenarios(repo)


def test_missing_scenario_type(repo):
    write(repo, SCEN, rows("AC-001-01", "AC-001-02", "AC-001-03", kinds="PNB"))
    assert cd.check_scenarios(repo) == ["scenarios: WORK-FR-001 has no type C"]


def test_missing_scenario_file(repo):
    (repo / SCEN).unlink()
    assert cd.check_scenarios(repo) == ["scenarios: no file for WORK-FR-001"]


def test_broken_row(repo):
    write(repo, SCEN, rows("AC-001-01", "AC-001-02", "AC-001-03", "AC-001-04") + "| AC-001-05 | P | g |\n")
    assert "scenarios: bad columns AC-001-05" in cd.check_scenarios(repo)


def test_broken_link(repo):
    write(repo, "docs/x.md", "[a](missing.md) [b](#top) [c](../README.md:1)\n")
    assert cd.check_links(repo) == ["links: docs/x.md -> missing.md"]


def test_unknown_scenario_ref(repo):
    write(repo, MODEL, "| User | log | AC-001-01, 09 |\n")
    assert cd.check_scenario_refs(repo) == [f"scenario refs: {MODEL} -> AC-001-09"]


def test_uncovered_scenario(repo):
    write(repo, CONTRACT, "| cmd | AC-001-01, 02, 04 |\n")
    assert cd.check_coverage(repo) == ["coverage: no contract for AC-001-03"]


def test_foreign_key_field_not_in_model(repo):
    write(repo, MODEL, "| User | email, catalog | |\n")
    assert cd.check_model_fields(repo) == ["model: no field identity.User.log"]


def test_broken_json(repo):
    write(repo, "docs/bad.schema.json", "{")
    errors = cd.check_json(repo)
    assert len(errors) == 1 and errors[0].startswith("json: docs/bad.schema.json")


def test_local_pdf_not_in_manifest(repo):
    write(repo, "sources/local.pdf", "private\n")
    assert cd.check_manifest(repo) == []
