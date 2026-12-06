# WORK-M1A-001 — отчёт

## Срез 1: каркас runner, capability, реестр, допуск
Изменено: `runner/` (`capability.py`, `registry.py`, `server.py`, `pyproject.toml`), `tests/runner/`, `pyproject.toml` (pythonpath и ruff src для `runner`).

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/runner` | ModuleNotFoundError: нет `edu_runner.capability` |
| GREEN | `pytest tests/runner` | 36 passed |
| Полный набор | `pytest` | 975 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-RUN-06, 07, 12 (в части привязки), повтор POST без повторного исполнения, привязка переживает перезапуск, валидация тела и лимит размера.

## Отклонения и решения
- Тесты runner лежат в общем наборе `tests/runner/`, `runner` добавлен в `pythonpath`: на срезе 2 им нужен настоящий `PostgresProvisioner` из платформы
- Compose-сервис, образ и учётная запись `runner_control` перенесены на срез 2: до подключения к кластеру им нечего запускать
- Исполнитель в тестах среза 1 заглушка на границе: SQL не исполняется, проверяется допуск. Настоящий исполнитель приходит в срезе 2
- Отказы capability (подпись, срок, audience) дают один ответ 401 без причины
- Прежнюю generation после reset runner отличает не по номеру, а по исчезнувшей базе (срезы 2-3): номера текущего поколения у runner нет. Привязка `db_name` и generation первого вызова проверяется уже здесь

## Не сделано и риски
- Исполнение SQL, таймер, отмена, Session, неизвестный исход, лимиты числа запросов: срезы 2-4
- CI с runner пока не менялся: ключ capability в тестах задаётся в коде
