# WORK-M1A-007 — отчёт

Паспорт: [WORK-M1A-007.md](../../WORK-M1A-007.md), принят 2026-12-06. Ветка `feature/group-transfer`, без push.

## Что сделано
- Срез 1: StudentTransfer (миграции 0003, 0004; grants только SELECT и INSERT), `transfer`, `current_membership`, `VersionConflict`, поле `version` в Membership
- Срез 2: `transfer_history`, сквозные проверки с courses

## RED и GREEN
| Срез | RED | GREEN |
|---|---|---|
| 1 | `pytest tests/modules/academic_structure/test_transfer*.py`, ImportError: нет `VersionConflict` и `transfer` | 637 passed |
| 2 | то же и `tests/foundation`, 7 failed: нет `transfer_history` | 648 passed |

Финал: ruff, `makemigrations --check`, `check_arch`, `check_docs` зелёные.

## Сценарии
F-TRF-01..15 покрыты тестами, включая гонку (F-TRF-09, три повтора) и права `edu_app` (F-TRF-14). F-TRF-11 и 12 проверены на стороне `courses`: зачисление и заявки не меняются, `check_access` следует за новой группой.

## Отклонения и решения
- Студент без группы и неизвестный студент дают одинаковый not_found: `identity.get_users` недоступен роли `transfer_officer`, а существование пользователя раскрывать не нужно. Паспорт и контракт поправлены
- Если параллельный перевод закрыл членство, пока команда ждала блокировку, ответ version_conflict (проверяется по наличию любых членств студента)
- Автор перевода хранится внешним ключом на пользователя, поэтому в тестах автор настоящий
- `VersionConflict` лежит в `academic_structure.exceptions` (в `shared.errors` его нет, `shared/` вне разрешённых путей)

## Не сделано и риски
- Ревью: [review.md](review.md), исправления повторно не ревьюились; CI нет (нет push)
- AC-002-03, 05, 08, 09, 11 вне среза, нужны `teaches`, сроки и отправки
- Страниц и служебной команды перевода нет, команда вызывается только из кода
- Перевод в группу вне потоков студента не запрещён: доступ закрывается до появления правила для новой группы
