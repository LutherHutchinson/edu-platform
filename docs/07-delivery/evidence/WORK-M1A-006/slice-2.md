# WORK-M1A-006 — срез 2: структура курса и преподаватели

Паспорт: [WORK-M1A-006](../../WORK-M1A-006.md). Окружение как в [срезе 1](slice-1.md).

## Изменения
- Модуль `courses`: CourseDefinition, CourseRelease, CourseOffering, OfferingGroup, CourseTeacherAssignment; `create_course`, `create_release`, `create_offering`, `assign_teacher`; права `edu_app` без DELETE
- Служебная команда `courses_setup`, описание в [environment.md](../../../05-development/environment.md)

## RED
`pytest tests/modules/courses`, exit 2: `ModuleNotFoundError: modules.courses`. Тесты в коммите `test: cover course setup and teachers`.

## GREEN
| Проверка | Результат |
|---|---|
| `pytest tests` | 450 passed, exit 0 |
| `ruff check .`, `ruff format --check .` | без замечаний |
| `makemigrations --check --dry-run` | изменений нет |
| `migrate` под ролью владельца | выполнен |
| `tools/check_arch.py`, `tools/check_docs.py` | ok |

Первый прогон после реализации: 6 тестов команды упали, `getpass` был импортирован по имени и не подменялся. Исправлено в команде.

## Трассировка
| Сценарий | Тест |
|---|---|
| F-CRS-01 | `test_course_setup.py::test_admin_builds_offering_with_teacher` |
| F-CRS-02 | `test_course_setup.py::test_setup_needs_admin` |
| F-CRS-03 | `test_course_setup.py::test_course_code_is_unique`; код группы проверен в срезе 1 |
| F-CRS-04 | `test_invalid_offering_is_rejected`, `test_teacher_group_must_belong_to_offering` |
| F-CRS-05 | `test_course_setup_races.py::test_concurrent_assignments_leave_one` |
| F-CRS-06 | `test_courses_setup_command.py::test_wrong_credentials_change_nothing` |

## Решения сверх паспорта
- Поток требует хотя бы одну группу, повтор группы в списке учитывается один раз, начало и конец могут совпадать
- Код курса до 50 знаков, название курса и потока до 200
- `courses_setup teacher` выдаёт роль и назначение одной транзакцией: при отказе назначения роль не остаётся

## Не проверено
- Команда не запускалась вручную из терминала, только через `call_command` с подменой ввода
- `teaching_offerings` и сверка сигнатур courses с контрактом переносятся в срез 4, когда модуль реализует весь объём паспорта
- CI на GitHub и независимое ревью
