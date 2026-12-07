# WORK-M1A-002 — отчёт

## Срез 1: запрос отправки, проверки, неизменяемая Submission
Изменено: `src/modules/assignments/{commands,submit,models,contracts,exceptions}.py` (`accept_submit`, проверки срока и политики, `Submission`, `SubmissionArtifact`, поля отправки в `Attempt`, `TooLate`, `IdempotencyMismatch`, `Unavailable`), миграции `0008_submission` и `0009_submission_grants` (grants без UPDATE и DELETE, триггер `submission is immutable`), `src/config/settings.py` (`SUBMIT_WITH_DB_ENABLED`), `tests/conftest.py` (очистка отправки при отключённых триггерах), документы контракта и модели данных.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/assignments/test_submit.py test_submission.py test_submit_races.py tests/foundation/test_contracts.py` | ImportError: нет `IdempotencyMismatch` и `Submission`; нет `accept_submit` |
| GREEN | те же файлы | 60 passed |
| Полный набор | `pytest` на стеке `ci-local` | 1580 passed; 31 падение из-за моего окружения (нет `COMPOSE_PROJECT_NAME`), после исправления окружения те же файлы 53 passed; ruff, `check_arch`, `check_docs`, `makemigrations --check` зелёные |

Сценарии: F-SUB-01 (время запроса, хеш, ключ и одна Operation, аудит без содержимого), F-SUB-02 (чужая и неизвестная попытка not_found, устаревшая ревизия, проверка входных данных), F-SUB-03 (закрытое задание, срок при manual и без политики, крайняя дата), F-SUB-04 (штраф и потолок принимают просрочку, личное продление, истёкшее продление), F-SUB-05 (повтор с тем же ключом, другой ключ, одинаковые и разные ключи в гонке, по три раунда), неизменяемость `Submission` и права `edu_app`.

## Решения и отклонения
- `expected_revision` это сумма ревизий слотов: любое сохранение её растит. Внесено в контракт.
- В `Attempt` добавлен `submit_key`: по нему повтор находит свою Operation, другой ключ получает conflict. Внесено в модель данных.
- Нет политики опоздания: просрочка отклоняется как при manual (решение владельца 7).
- Один запрос отправки на попытку держится блокировкой строки `Attempt`; `Submission.attempt` это `OneToOne`, поэтому отдельной уникальности по ключу нет.
- Аудит `attempt.submit_accepted` содержит ревизию и uuid операции, ответы студента в него не пишутся.

## Не сделано и риски
- Заморозка, снимок, `complete_submit`, `fail_submit`, `SubmissionAccepted`: срез 2. Обработчик операции не зарегистрирован, поэтому принятая операция пока остаётся в очереди (воркер помечает её unknown).
- `submit_accepted_at` после окончательного сбоя: срез 3.
- Значение `SUBMIT_WITH_DB_ENABLED` по умолчанию (выключено) прочитано из кода, отдельного теста нет: проверить на ревью.
- Независимое ревью среза по вашему запросу.
