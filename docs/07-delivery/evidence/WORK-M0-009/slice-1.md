# WORK-M0-009, срез 1: каркас, окружение, CI, архитектурные проверки

## RED
Дата: 2026-12-05. PostgreSQL 18 из `deploy/compose.yaml` запущен и healthy. Заглушки: настройки со значениями по умолчанию для секретов, пустой urlconf, `tools/check_arch.py` без проверок.

```
uv run --env-file .env pytest -q tests/foundation tests/tools/test_check_arch.py
exit 1: 26 failed, 13 passed
```

| Сценарий | Причина падения |
|---|---|
| F-ENV-02, 4 теста | `manage.py check` завершается успешно без секрета: есть значение по умолчанию |
| F-ENV-03, 2 теста | `/health/ready` не существует, ответ 404 вместо JSON |
| F-ARC-01, F-ARC-02, 20 тестов | проверка не возвращает нарушений |

Прошли сразу: разрешённые импорты (10), проверка самого репозитория (1), оба теста F-ARC-03. У F-ARC-03 нет RED: расхождение моделей и миграций обнаруживает встроенная команда `makemigrations --check`, тесты фиксируют её поведение для CI.

## Список падений
```
FAILED tests/foundation/test_env.py::test_ready - ValueError: Content-Type he...
FAILED tests/foundation/test_env.py::test_missing_secret_stops_startup[None-DJANGO_SECRET_KEY]
FAILED tests/foundation/test_env.py::test_missing_secret_stops_startup[None-POSTGRES_PASSWORD]
FAILED tests/foundation/test_env.py::test_missing_secret_stops_startup[-DJANGO_SECRET_KEY]
FAILED tests/foundation/test_env.py::test_missing_secret_stops_startup[-POSTGRES_PASSWORD]
FAILED tests/foundation/test_env.py::test_ready_without_database - json.decod...
FAILED tests/tools/test_check_arch.py::test_import_outside_dependencies[from modules.identity import queries]
FAILED tests/tools/test_check_arch.py::test_import_outside_dependencies[import modules.identity.queries]
FAILED tests/tools/test_check_arch.py::test_import_outside_dependencies[from modules.identity.contracts import Actor]
FAILED tests/tools/test_check_arch.py::test_import_outside_dependencies[from ..identity import queries]
FAILED tests/tools/test_check_arch.py::test_import_outside_dependencies[def f():\n    from modules.identity import commands]
FAILED tests/tools/test_check_arch.py::test_dependency_is_not_transitive - As...
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from modules.audit import models]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from modules.audit.models import AuditEvent]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[import modules.audit.models]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from modules.audit import services as commands]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from ..audit import models]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from ..audit.models import AuditEvent]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from modules.audit import *]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[import modules.audit]
FAILED tests/tools/test_check_arch.py::test_import_of_foreign_internals[from modules import audit]
FAILED tests/tools/test_check_arch.py::test_nested_file_resolves_relative_import
FAILED tests/tools/test_check_arch.py::test_shared_does_not_import_modules - ...
FAILED tests/tools/test_check_arch.py::test_config_uses_public_surface_and_urls
FAILED tests/tools/test_check_arch.py::test_urls_are_internal_for_modules - A...
FAILED tests/tools/test_check_arch.py::test_unregistered_module - AssertionEr...
```

## GREEN
Дата: 2026-12-05, commit `ffd5ce4`.

| Команда | Exit | Результат |
|---|---|---|
| `uv run --env-file .env pytest -q tests/foundation tests/tools/test_check_arch.py` | 0 | 39 passed |
| `uv run ruff check .` | 0 | без замечаний |
| `uv run ruff format --check .` | 0 | без изменений |
| `uv run pytest -q` с `UV_ENV_FILE=.env` | 0 | 63 passed |
| `uv run python tools/check_arch.py` | 0 | `arch: ok` |
| `uv run python tools/check_docs.py` | 0 | `docs: ok` |

REFACTOR: отдельных изменений после GREEN нет.

## F-ENV-01: чистый клон
Клон ветки в пустую папку, отдельный проект Compose с новым томом, команды из `environment.md`, `.env` из `.env.example` со случайными секретами.

| Шаг | Результат |
|---|---|
| `uv sync --locked` | exit 0 |
| `docker compose ... up -d --wait` | exit 0, БД healthy |
| `manage.py migrate` | exit 0, `No migrations to apply` |
| ruff, format, pytest, makemigrations check, check_arch, check_docs | exit 0, 63 passed |
| `runserver`, `GET /health/ready` | 200 `{"status": "ok"}` |
| то же после остановки БД | 503 `{"status": "unavailable"}`, в логе `readiness: database unavailable (OperationalError)` |

## Версии
Python 3.13.0, Django 6.1.4, psycopg 3.3.9, pytest-django 4.14.0, uv 0.11.16, `postgres:18` (18.7) `sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328`. Несовместимости Django 6.1 с Python 3.13 и PostgreSQL 18 на проверенном объёме нет.

## Не проверено
- CI на GitHub не запускался: нужен push с разрешения владельца, G2-02 не подтверждён. Локально проверено только, что Compose принимает переменные из окружения job
- F-ENV-01 «миграции применены» выполнен на пустом наборе: приложений Django пока нет, повторить после identity
- Роли БД владельца и приложения: срез audit
- Статусы G2 в `quality-gates.yaml` не менялись, независимого ревью не было
