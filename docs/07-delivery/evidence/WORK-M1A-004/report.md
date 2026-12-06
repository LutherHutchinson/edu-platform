# WORK-M1A-004 — отчёт

Паспорт: [WORK-M1A-004.md](../../WORK-M1A-004.md), принят 2026-12-06. Ветка `docs/work-m1a-004`, без push.

## Что сделано
- Срез 1: модуль `operations` (Operation, миграции 0001, 0002; grants без DELETE), `begin`, `start`, `heartbeat`, `succeed`, `fail`, `mark_unknown`, FSM с проверкой попытки
- Срез 2: OutboxMessage и InboxMessage (миграции 0003, 0004; у outbox UPDATE только `published_at`), `publish`, `once`, `relay_outbox`
- Срез 3: `celery 5.7.0`, `redis 8.2.0`, сервис Redis в `deploy/compose.yaml` (образ по digest, без сохранения на диск), Celery-приложение `config.celery`, реестр видов и подписчиков, `worker.execute`, `sweep`, `deliver`, `reconcile`, задачи `operations.execute`, `sweep`, `relay`, `deliver_event`

## RED и GREEN
| Срез | RED | GREEN |
|---|---|---|
| 1 | `pytest tests/modules/operations`, ModuleNotFoundError: нет `modules.operations` | 780 passed |
| 2 | `pytest tests/modules/operations`, ImportError: нет `Event` и `relay` | 801 passed |
| 3 | `pytest tests/modules/operations`, ImportError: нет `registry`, `worker`, `tasks` | 830 passed |

Финал: ruff, `makemigrations --check`, `check_arch`, `check_docs` зелёные. Тесты операций (95) прошли три раза подряд, включая конкурентные и тесты на реальном воркере.

## Сценарии
F-OPS-01..19 покрыты. Проверки на настоящем Redis и Celery-воркере (`celery.contrib.testing.start_worker`, eager не используется): доставка после `begin` (01), три приёма одной доставки (17), очередь стёрта и восстановлена из PostgreSQL (16), сбой после эффекта сверяется, не повторяется (18), повторная доставка события потребитель обрабатывает один раз (13). Конкурентные: `begin` (04), `start` (06), два relay (12), `once` (15) на отдельных соединениях.

## Отклонения и решения
- `register(...)` вынесен из таблицы контрактов в текст: у него нет `actor`
- Добавлены вне паспорта, нужны для проверки AC-010-13 сквозь брокер: `subscribe(event_type, consumer, handler)`, задача `operations.deliver_event` с повтором при сбое потребителя, исключение `HandlerFailed(code)` (эффекта точно не было, иначе любое исключение обработчика даёт unknown)
- `relay_outbox` лежит в `modules.operations.relay`, не в командах
- `reconcile` для вида, которого нет в реестре, даёт not_found, операция остаётся unknown
- Сверка контрактов пропускает модуль без `queries.py`
- Операции не проверяют роли: внутренний API без веб-входа

## После ревью
Исправлены P1 (потеря события при очистке Redis, `delivered_at`) и P2-P3 по [review.md](review.md). Набор: 846 passed, ruff, `check_arch`, `check_docs`, `makemigrations --check` зелёные.

## Не сделано и риски
- Ревью: [review.md](review.md), исправления проверены тестами, повторно независимо не ревьюились; G1-08 не отмечен, CI нет (нет push)
- Тестовый воркер работает потоком в процессе pytest, а не отдельным процессом: падение процесса воркера (SIGKILL) моделируется состоянием БД, не убийством
- Redis в compose без пароля, только `127.0.0.1`; для развёртывания нужна защита вне M1a
- Пороги (60, 30, 10, 15 с) временные, как записано в паспорте
- Запуск sweeper и relay по расписанию требует `celery beat`, в тестах задачи вызываются напрямую
- Отмена операции (`cancelled`) не реализована
