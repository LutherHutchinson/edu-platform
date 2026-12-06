# WORK-M1A-009 — отчёт

## Срез 1: модель Deadline и set_deadline
Изменено: `src/modules/courses/{models,contracts,commands}.py`, миграции 0007 (модель) и 0008 (grants: только SELECT и INSERT), `tests/modules/courses/test_deadlines*.py`, grants-тест, `tests/course_support.py` (`enroll`), очистка таблиц в `tests/conftest.py`, контракты и модель данных, `tests/foundation/test_contracts.py` (`set_deadline` выходит из отложенных).

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/courses/test_deadlines.py` | ошибка импорта `DeadlineScope` |
| GREEN | `pytest tests/modules/courses tests/foundation` | 292 passed |
| Полный набор | `pytest` | 1178 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-DLN-01..09 (групповой срок, личное продление, чужой поток и группа, роли, невалидные данные, версии, неверный и пустой `expected_number`, гонка двух правок и двух первых вызовов, сбой аудита, права `edu_app` без UPDATE и DELETE).

## Решения и отклонения
- Версия считается как максимум номера по области и заданию; параллельный вызов с тем же номером ловится уникальным ограничением и даёт `version_conflict`
- Личное продление: студент зачислен и состоит в указанной группе (иначе not_found и validation); область преподавателя проверяется по этой группе
- `assignment` без проверки существования до WORK-M1A-010

## Не сделано и риски
- `effective_deadline` и перевод между группами: срез 2
- Независимое ревью: по вашему запросу

## Срез 2: effective_deadline
Изменено: `src/modules/courses/queries.py`, контракт (`effective_deadline(user, offering, assignment)`), `tests/modules/courses/test_deadlines_effective.py`, `tests/foundation/test_contracts.py` (отложенных команд по срокам не осталось).

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/courses/test_deadlines_effective.py` | AttributeError: нет `effective_deadline` |
| GREEN | `pytest tests/modules/courses tests/foundation` | 302 passed |
| Полный набор | `pytest` | 1188 passed; ruff, `check_arch` зелёные |

Сценарии: F-DLN-10..14 (групповой срок, последняя версия, личное продление только у своего студента, нет срока, перевод в другую группу переключает на срок новой группы, личные версии переживают перевод, чужой актор и гость получают forbidden, без зачисления и после отчисления None).

## Не сделано и риски
- Признак своевременности, штраф, фиксация версии срока при отправке: WORK-M1A-002 и 010
- Независимое ревью: по вашему запросу
