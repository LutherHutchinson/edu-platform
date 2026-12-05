# WORK-M1A-006 — срез 4: решения по заявкам и страницы

Паспорт: [WORK-M1A-006](../../WORK-M1A-006.md). Окружение как в [срезе 1](slice-1.md).

## Изменения
- `courses`: `approve_join`, `reject_join`, `teaching_offerings`, `offering_invites`, `pending_requests`, `my_requests`
- страницы `/courses/join`, `/teaching`, `/teaching/<поток>` на шаблонах Django
- сверка сигнатур `courses` с контрактом, отложенные команды названы в паспорте

## RED
| Тесты | Результат до реализации |
|---|---|
| решения и списки, коммит `test: cover join decisions and lists` | `pytest tests/modules/courses tests/foundation/test_contracts.py`, exit 2: нет `courses.queries`; сверка контракта courses падает |
| страницы, коммит `test: cover course enrollment pages` | `pytest tests/modules/courses/test_courses_web.py`: 19 failed, 1 passed, маршрутов нет |

После реализации 4 теста страниц падали из-за обвязки: вход в тесте не создавал роль `teacher` в БД. Исправлен помощник `signed_in`, ожидания тестов не менялись.

## GREEN
| Проверка | Результат |
|---|---|
| `pytest tests` | 556 passed, exit 0 |
| `ruff check .`, `ruff format --check .` | без замечаний |
| `makemigrations --check --dry-run` | изменений нет |
| `tools/check_arch.py`, `tools/check_docs.py` | ok |

## Браузер
Локальный сервер под ролью `edu_app`, синтетические учётные записи. Пройдено: вход преподавателя с TOTP, создание кода, вход студента, заявка по коду строчными буквами с пробелами, подтверждение преподавателем. Отклонение, отключение кода и отказы в браузере не проходились, они покрыты тестами.

## Трассировка
| Сценарий | Тесты `tests/modules/courses/` |
|---|---|
| AC-001-02, 18 | `test_approval_enrolls_and_adds_to_group`, `test_rejection_leaves_no_enrollment` |
| AC-001-10 | `test_only_teacher_with_mfa_decides`, `test_teacher_without_mfa_is_refused` |
| AC-001-19 | `test_only_teacher_with_mfa_decides`, `test_other_area_does_not_see_request` |
| AC-001-21, F-ENR-11 | `test_one_decision_wins`, `test_approvals_into_different_groups_leave_one` |
| F-ENR-08, 09, 10 | `test_other_group_is_refused_without_stopping_batch`, `test_second_course_keeps_membership`, `test_failed_audit_leaves_request_pending` |
| F-ENR-12, 13, 14 | `test_teacher_sees_own_area`, `test_student_sees_own_requests`, `test_post_without_csrf_token_is_refused`, `test_closed_offering_takes_no_approval` |

## Решения сверх паспорта
- Срок кода на странице задаётся в часах, от 1 до 8784, и показывается в UTC
- Сбой не из `AppError` прерывает пачку: решённые до него заявки остаются решёнными
- Страницы подтверждения и создания кода отвечают 200 без перенаправления, чтобы показать результат
