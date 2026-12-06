# WORK-M1A-013 — отчёт

## Срез 1: модели, target, capability, клиент runner
Изменено: `src/modules/execution/` (модели, миграции 0001 и 0002 с grants для `edu_app`, `capability.py`, `runner.py`, `contracts.py`), `environments.queries.target` и `EnvTarget`, настройки `RUNNER_URL`, `RUNNER_CAPABILITY_KEY`, `EXECUTION`, контракты и модель данных, `tests/modules/execution/`, `tests/modules/environments/test_target.py`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/execution tests/modules/environments/test_target.py` | ModuleNotFoundError: нет `modules.execution` |
| GREEN | то же | 24 passed |
| Полный набор | `pytest` | 1080 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-EXE-05, 16, 17 (модели, права, target, capability, клиент на настоящем runner и кластере, обрыв и отказ соединения).

## Отклонения и решения
- `env_support.py` перенесён из `tests/modules/environments/` в `tests/`, `proxy.py` из `tests/runner/` в `tests/`: нужны обоим наборам
- `runner_ref` и `stored_object` не заведены (см. модель данных)
- Клиент различает `sent=False` (отказ соединения, ничего не отправлено) и `sent=True` (после начала отправки), повторной отправки в клиенте нет
- Контракт `has_open_transaction` в тесте контрактов в DEFERRED до среза 3, `execution` в список модулей добавится после срезов 2-3

## Не сделано и риски
- `run`, `get`, `cancel`, аудит, идемпотентность: срез 2; сессии: срез 3
- Лимиты не продуктовые (OQ-W17); `contracts/runner.md` не обновлялся

## Срез 2: run, get, cancel (Statement)
Изменено: `src/modules/execution/{commands,queries,jobs,exceptions,contracts,runner}.py`, `environments.queries.generation_target`, `EnvTarget.generation_uuid`, FK на поколение теперь по `uuid` (миграция 0001 пересоздана, срез не влит), константа аудита `EXECUTION`, контракты, `tests/modules/execution/test_run*.py`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/execution/test_run.py` | ImportError: нет `modules.execution.commands` |
| GREEN | `pytest tests/modules/execution tests/modules/environments tests/foundation` | 202 passed |
| Полный набор | `pytest` | 1111 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-EXE-01..04, 06..11, 15, 16, 17 и F-EXE-05 для run, get, cancel. Тесты идут на настоящем runner в потоке и настоящем кластере; обрыв воспроизведён TCP-прокси, число вызовов runner считает прокси.

## Решения и отклонения
- Сверка отсечённого поколения: добавлен запрос `environments.generation_target(generation)`, иначе `get` после reset не мог бы найти базу запуска; имя базы в таблицах execution по-прежнему не хранится
- Результат пишется только для итоговых статусов (succeeded, sql_error, infra_error, cancelled); у `unknown` результата нет, пока сверка не назовёт исход
- Отказы runner до исполнения (429, stale_generation, environment_blocked, binding_conflict) записываются как `infra_error` с кодом и поднимают `RateLimited`, `VersionConflict`, `Conflict`
- `cancel` при недоступном runner поднимает `Unavailable` и состояние не меняет
- Параметр `session` пока допускает только `None`; сессии в срезе 3

## Не сделано и риски
- Сессии: срез 3. Повторный `run` с тем же ключом после reset даёт `version_conflict`, а не прежний запуск (target проверяется раньше ключа)
- Лимиты не продуктовые (OQ-W17)
