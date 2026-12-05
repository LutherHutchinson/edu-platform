# WORK-M1A-006 — срез 1: группы и запросы identity

Паспорт: [WORK-M1A-006](../../WORK-M1A-006.md). PostgreSQL 18 из `deploy/compose.yaml`, отдельный проект Compose для worktree, данные синтетические.

## Изменения
- Модуль `academic_structure`: Group, GroupMembership, `create_group`, `add_membership`, `current_group`, `get_groups`, права `edu_app` без DELETE
- `identity`: `find_user`, `get_users`, DTO `UserCard`
- `GroupMembership.user` ссылается на пользователя по UUID, чужая модель не импортируется

## RED
До реализации, тесты в коммите `test: cover academic groups and user lookup`.

| Команда | Exit | Причина |
|---|---|---|
| `pytest tests/modules/academic_structure tests/modules/identity/test_identity_lookup.py tests/foundation/test_contracts.py` | 2 | `ModuleNotFoundError: modules.academic_structure` |
| `pytest tests/modules/identity/test_identity_lookup.py tests/foundation/test_contracts.py` | 1 | 15 failed, 3 passed: нет `find_user`, `get_users` и модуля |

Остальные тесты до реализации: 354 passed.

Тест одновременного повтора в ту же группу и тест прав `edu_app` добавлены после этого прогона и отдельно в RED не наблюдались.

## GREEN
| Проверка | Результат |
|---|---|
| `pytest tests` | 401 passed, exit 0 |
| `ruff check .`, `ruff format --check .` | без замечаний |
| `makemigrations --check --dry-run` | изменений нет |
| `migrate` под ролью владельца | выполнен |
| `tools/check_arch.py`, `tools/check_docs.py` | ok |

Первый прогон после реализации: упал только тест прав, ORM отказала по PROTECT раньше PostgreSQL. Тест переписан на прямой DELETE.

## Трассировка
| Сценарий | Тест |
|---|---|
| F-GRP-01 | `test_academic_structure_races.py::test_concurrent_memberships_leave_one_active` |
| F-GRP-02 | `test_academic_structure.py::test_same_group_returns_same_membership` |
| F-GRP-03 | `test_academic_structure.py::test_closed_group_accepts_nobody` |

## Решения сверх паспорта
- `current_group` видят сам студент и teacher или admin с MFA; `get_groups` доступен любому вошедшему
- Код группы до 50 знаков, название до 200, год набора 1990–2100, уникальность кода с учётом регистра

## Не проверено
- CI на GitHub: push не делался
- Независимое ревью среза не проводилось
