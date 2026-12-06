from pathlib import Path

import pytest
import yaml

import check_arch as ca

ROOT = Path(__file__).resolve().parents[2]
DEPS = {"audit": [], "identity": ["audit"], "courses": ["identity"]}


def write(root, path, text):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, "docs/02-architecture/dependencies.yaml", yaml.safe_dump({"sync": DEPS}))
    for name in DEPS:
        write(tmp_path, f"src/modules/{name}/__init__.py", "")
    return tmp_path


@pytest.mark.parametrize(
    "code",
    [
        "from modules.audit import commands",
        "from modules.audit import commands, queries, contracts, exceptions",
        "from modules.audit.contracts import AuditRecord",
        "import modules.audit.queries",
        "from modules.identity import models",
        "from modules.identity.models import User",
        "from . import models",
        "from .models import User",
        "from shared import actor",
        "import django.db.models",
    ],
)
def test_allowed_imports(repo, code):
    write(repo, "src/modules/identity/services.py", code + "\n")

    assert ca.run(repo) == []


@pytest.mark.parametrize(
    "code",
    [
        "from modules.identity import queries",
        "import modules.identity.queries",
        "from modules.identity.contracts import Actor",
        "from ..identity import queries",
        "def f():\n    from modules.identity import commands",
    ],
)
def test_import_outside_dependencies(repo, code):
    write(repo, "src/modules/audit/services.py", code + "\n")

    errors = ca.run(repo)

    assert errors == ["arch: src/modules/audit/services.py: audit must not depend on identity"]


def test_dependency_is_not_transitive(repo):
    write(repo, "src/modules/courses/services.py", "from modules.audit import commands\n")

    assert ca.run(repo) == ["arch: src/modules/courses/services.py: courses must not depend on audit"]


@pytest.mark.parametrize(
    "code",
    [
        "from modules.audit import models",
        "from modules.audit.models import AuditEvent",
        "import modules.audit.models",
        "from modules.audit import services as commands",
        "from ..audit import models",
        "from ..audit.models import AuditEvent",
        "from modules.audit import *",
        "import modules.audit",
        "from modules import audit",
    ],
)
def test_import_of_foreign_internals(repo, code):
    write(repo, "src/modules/identity/services.py", code + "\n")

    errors = ca.run(repo)

    assert len(errors) == 1
    assert errors[0].startswith("arch: src/modules/identity/services.py: internal import modules.audit")


def test_nested_file_resolves_relative_import(repo):
    write(repo, "src/modules/identity/web/views.py", "from ...audit import models\nfrom ..models import User\n")

    assert ca.run(repo) == ["arch: src/modules/identity/web/views.py: internal import modules.audit.models"]


def test_shared_does_not_import_modules(repo):
    write(repo, "src/shared/actor.py", "from modules.identity import contracts\n")

    assert ca.run(repo) == ["arch: src/shared/actor.py: shared must not depend on identity"]


def test_config_uses_public_surface_and_urls(repo):
    write(repo, "src/config/urls.py", "from modules.identity import urls\n")
    assert ca.run(repo) == []

    write(repo, "src/config/health.py", "from modules.identity import models\n")
    assert ca.run(repo) == ["arch: src/config/health.py: internal import modules.identity.models"]


def test_urls_are_internal_for_modules(repo):
    write(repo, "src/modules/courses/urls.py", "from modules.identity import urls\n")

    assert ca.run(repo) == ["arch: src/modules/courses/urls.py: internal import modules.identity.urls"]


def test_unregistered_module(repo):
    write(repo, "src/modules/billing/__init__.py", "")

    assert ca.run(repo) == ["arch: src/modules/billing: not in dependencies.yaml"]


def test_repository_passes():
    assert ca.run(ROOT) == []


PUBLIC_QUERIES = """from django.db import models
from modules.audit.contracts import ObjectRef
from modules.audit.models import AuditEvent
from shared.errors import Forbidden

LIMIT = 1


def events_for():
    return models, AuditEvent, ObjectRef, Forbidden
"""


@pytest.mark.parametrize(
    "code",
    [
        "from modules.audit.queries import events_for, LIMIT",
        "from modules.audit.queries import ObjectRef, Forbidden",
        "from modules.audit import queries\nqueries.events_for()",
    ],
)
def test_own_names_of_public_part_are_allowed(repo, code):
    write(repo, "src/modules/audit/queries.py", PUBLIC_QUERIES)
    write(repo, "src/modules/identity/services.py", code + "\n")

    assert ca.run(repo) == []


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("from modules.audit.queries import AuditEvent", "AuditEvent"),
        ("from modules.audit.queries import models", "models"),
        ("from modules.audit import queries\nqueries.AuditEvent.objects.all()", "AuditEvent"),
        ("from modules.audit import queries as q\nq.AuditEvent", "AuditEvent"),
        ("import modules.audit.queries\nmodules.audit.queries.AuditEvent", "AuditEvent"),
        ("import modules.audit.queries as q\nq.AuditEvent", "AuditEvent"),
        ("from modules.audit.queries import *", "*"),
    ],
)
def test_reexport_through_public_part_is_internal(repo, code, name):
    write(repo, "src/modules/audit/queries.py", PUBLIC_QUERIES)
    write(repo, "src/modules/identity/services.py", code + "\n")

    assert ca.run(repo) == [f"arch: src/modules/identity/services.py: internal import modules.audit.queries.{name}"]


@pytest.mark.parametrize(
    "code",
    [
        "from modules.identity import commands, queries, contracts, exceptions",
        "from modules.courses.queries import teaches",
        "import modules.audit.contracts",
        "from workflows import helpers",
    ],
)
def test_workflow_uses_public_surface_of_any_module(repo, code):
    write(repo, "src/workflows/password_reset.py", code + "\n")

    assert ca.run(repo) == []


@pytest.mark.parametrize(
    "code",
    [
        "from modules.identity import models",
        "from modules.identity.models import User",
        "import modules.courses.access",
        "from modules.audit import services as commands",
    ],
)
def test_workflow_does_not_touch_internals(repo, code):
    write(repo, "src/workflows/password_reset.py", code + "\n")

    errors = ca.run(repo)

    assert len(errors) == 1
    assert errors[0].startswith("arch: src/workflows/password_reset.py: internal import modules.")


@pytest.mark.parametrize("code", ["from workflows import password_reset", "import workflows.password_reset"])
def test_modules_do_not_import_workflows(repo, code):
    write(repo, "src/modules/identity/services.py", code + "\n")

    assert ca.run(repo) == ["arch: src/modules/identity/services.py: modules must not import workflows"]
