# WORK-M1A-031, отчёт

2026-12-15, локальный стенд.

## Сделано
- `TIME_ZONE` берётся из `PLATFORM_TIME_ZONE`, по умолчанию `Europe/Moscow`; миграций нет
- введённые в формах сроки и доступность читаются в поясе вуза
- из форм и списка кодов приглашения убран UTC, страница «Доступ и сроки» называет пояс

## RED и GREEN
RED: 6 тестов падали из-за UTC (ввод срока, название пояса на страницах, срок в 00:30 в календаре недели), 87 в тех же файлах проходили.

GREEN: `tests/workflows`, `tests/modules/{courses,identity,knowledge}`, `tests/foundation` без `test_assessment.py` и `test_check_attack.py`: 1239 прошли. 30 падений бэкапа и лога были из-за имени compose-проекта, повторный прогон этих файлов с верным именем: 53 прошли. `ruff`, `check_arch`, `check_docs` чистые.

## Приёмка
| Дано | Доказательство |
|---|---|
| ввод 15:00 сохраняется как 12:00 UTC | `test_the_entered_deadline_is_university_time` |
| поля показывают московское время, пояс назван | `test_the_page_lists_what_the_course_has_with_current_values` |
| срок в 00:30 стоит в своём дне | `test_a_deadline_after_midnight_stands_on_its_university_day` |

## Не проверено локально
- `test_assessment.py`, `test_check_attack.py`, `test_assessment_worker.py::test_checks_above_slot_count_all_complete_without_retries`, `test_student_practice_submit.py::test_submission_reaches_real_workers_and_shows_only_public_result`: локальный `check-db` нездоров, проверяет CI
- вид страниц в браузере
- независимое ревью
