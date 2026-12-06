# WORK-M1A-011 — отчёт

Паспорт: [WORK-M1A-011.md](../../WORK-M1A-011.md), принят 2026-12-06. Ветка `feature/course-availability`, без push.

## Что сделано
- Срез 1: AvailabilityRule (миграции 0005, 0006 с grants без DELETE), `set_availability`, `VersionConflict` в `courses.exceptions`
- Срез 2: `queries.check_access(actor, user, offering, target, at)`
- Срез 3: ссылки на `/courses/join` и `/teaching` на странице входа для вошедшего пользователя

## RED и GREEN
| Срез | RED | GREEN |
|---|---|---|
| 1 | `pytest tests/modules/courses/test_availability*.py test_courses_grants.py`, сбор падает: нет `Target` в contracts (функции ещё нет) | 583 passed |
| 2 | `pytest tests/modules/courses/test_availability_access.py`, 11 failed: нет `check_access` | 594 passed |
| 3 | `pytest ... -k login_page_links`, ссылки на странице нет | 595 passed |

Финал: ruff, `makemigrations --check`, `check_arch`, `check_docs` зелёные.

## Сценарии
F-AVL-01..14 и 16 покрыты тестами, включая гонки (F-AVL-07) и права `edu_app`. AC-001-05, 09 проверены через F-AVL-10, 11. F-AVL-15 проверен тестом страницы, в браузере не смотрелся.

## Отклонения от паспорта и решения
- Чужая группа своего потока даёт forbidden, чужой поток not_found (как `require_area` в 006); паспорт поправлен
- Добавлен F-AVL-16: `check_access` проверяет только самого студента (актор должен совпадать с `user`), `at` с часовым поясом
- `VersionConflict` лежит в `courses.exceptions`, а не в `shared.errors`: `shared/` вне разрешённых путей. Веб-слой `courses` не знает код `version_conflict`, но страниц у `set_availability` пока нет
- Переменные `JOIN_FAILURE_LIMIT` и `JOIN_ADDR_LIMIT` в `.env.example` не добавлены: доступ к файлу запрещён настройками прав. Описаны в `docs/05-development/environment.md`

## Не сделано и риски
- Ревью: [review.md](review.md), исправления повторно не ревьюились; CI нет (нет push)
- G3-01 не отмечен; AC-001-05, 09 закрыты на уровне `check_access`, без реального ресурса курса
- Страницы управления доступностью нет, преподаватель пока вызывает `set_availability` только из кода
