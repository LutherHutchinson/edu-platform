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

## Срез 2: операция отправки, снимок, фиксация, событие
Изменено: `src/modules/assignments/{commands,queries,submitting,submit,contracts,models,apps}.py` (`complete_submit`, `fail_submit`, `get_submission`, `can_review`, обработчик вида `assignments.submit`, DTO `SubmissionRef` и `ArtifactRef`, регистрация вида при старте), `src/modules/courses/queries.py` (`enrollment_of`), документы контракта (`assignments-and-grades.md`, `access-and-course.md`), `tests/foundation/test_contracts.py` (команды вышли из отложенных).

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/assignments/test_submit_service.py test_submit_flow.py tests/modules/courses/test_enrollment_of.py tests/foundation/test_contracts.py` | ImportError: нет `modules.assignments.queries` и `submitting`; нет `enrollment_of`; контракт не сходится |
| GREEN | те же файлы | 43 passed (10 сценариев на настоящем кластере PostgreSQL 18) |
| Полный набор | `pytest` на стеке `ci-local` | 1639 passed за 5:01; ruff, `check_arch`, `check_docs`, `makemigrations --check` зелёные |

Сценарии: F-SUB-01 (Submission с артефактами code и db_snapshot, одно SubmissionAccepted, схема события), F-SUB-02 (чтение отправки владельцем и преподавателем области, чужим NotFound), F-SUB-04 (опоздание и версия политики), F-SUB-06 (запись во время отправки: в снимке или отклонена), F-SUB-07 (три сбоя снимка, переполнение без повторов, срок по времени запроса, прежнее состояние после правок студента), F-SUB-08 (повторная доставка после успеха, сверка).

## Решения и отклонения
- Токен заморозки равен uuid операции отправки: повторные доставки доводят то же дело (freeze, snapshot и complete_submit идемпотентны).
- Обработчик действует от имени владельца попытки для команд среды и чтения срока: `freeze`, `snapshot`, `unfreeze`, `snapshot_ref` и `effective_deadline` разрешены только самому студенту. Это зафиксировано в коде комментарием; права сверх роли студента не появляются.
- `complete_submit` и `fail_submit` требуют служебный контекст: роль `service` без пользователя. Раньше такого соглашения в коде не было; роль не выдаётся пользователям.
- После сбоя `submit_operation` остаётся в попытке, очищается только `submit_key`: так повторный `fail_submit` безопасен. В тестах среза это ожидание уточнено относительно RED.
- Просрочка считается по `submit_accepted_at`, срок берётся по последней версии на момент фиксации. Если преподаватель сдвинет срок между запросом и фиксацией, учтётся новый срок: риск, записан ниже.
- В `courses` добавлен `enrollment_of(user, offering)` по решению владельца: событию нужен `enrollment`. Контракт обновлён.
- Контракт `execution.has_open_transaction` уже есть в таблице (отложен); для AC-009-22 это меняет решение 3: запрос предусмотрен, не хватает его реализации в execution и runner.

## Не сделано и риски
- AC-009-22 (`session_open`): ждёт `execution.has_open_transaction` и решения владельца по зависимости `assignments` от `execution`.
- Падение процесса на каждой границе и `submit_accepted_at` после окончательного сбоя: срез 3.
- Срок на момент фиксации, а не на момент запроса (см. выше).
- Если разморозка после успешной фиксации не удалась, среду заберёт `recover`; на исход отправки это не влияет.
- Независимое ревью по вашему запросу.
