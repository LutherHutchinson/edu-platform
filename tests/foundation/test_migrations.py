from helpers import run

CHECK = ("manage.py", "makemigrations", "--check", "--dry-run")
MODEL = """from django.db import models


class Item(models.Model):
    title = models.CharField(max_length=10)
"""


def test_project_has_no_missing_migrations():
    res = run(*CHECK)

    assert res.returncode == 0, res.stdout + res.stderr


def test_model_without_migration_fails(tmp_path):
    app = tmp_path / "drift"
    (app / "migrations").mkdir(parents=True)
    (app / "__init__.py").touch()
    (app / "migrations" / "__init__.py").touch()
    (app / "models.py").write_text(MODEL)
    (tmp_path / "drift_settings.py").write_text(
        "from config.settings import *\nINSTALLED_APPS = [*INSTALLED_APPS, 'drift']\n"
    )

    res = run(*CHECK, env={"DJANGO_SETTINGS_MODULE": "drift_settings"}, path=[tmp_path])

    assert res.returncode == 1, res.stderr
    assert "Create model Item" in res.stdout
    assert not list((app / "migrations").glob("0001*"))
