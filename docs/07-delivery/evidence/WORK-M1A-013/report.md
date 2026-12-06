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
