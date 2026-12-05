import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(*args, env=None, path=()):
    """Запускает python в отдельном процессе; env со значением None удаляет переменную."""
    full = dict(os.environ) | {"PYTHONPATH": os.pathsep.join([str(ROOT / "src"), *map(str, path)])}
    # процесс стартует как приложение, а не как тесты под владельцем
    full["DJANGO_SETTINGS_MODULE"] = "config.settings"
    full.pop("DJANGO_DB_ROLE", None)
    for name, value in (env or {}).items():
        if value is None:
            full.pop(name, None)
        else:
            full[name] = value
    return subprocess.run([sys.executable, *args], cwd=ROOT, env=full, capture_output=True, text=True, timeout=60)
