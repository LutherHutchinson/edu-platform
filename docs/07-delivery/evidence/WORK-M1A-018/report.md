# WORK-M1A-018: отчёт

## Срез 1: «Мои курсы» и страница курса

Изменено: запросы `courses.my_offerings`, `courses.offering_schedule`, `knowledge.lecture_titles`, `assignments.assignment_titles`; склейка `src/workflows/student.py`; страницы `/my/courses` и `/my/courses/<поток>`; пункт меню «Мои курсы»; контракты дополнены.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/workflows/test_student_courses.py` | 7 failed, 2 passed |
| Полный прогон | `pytest tests/foundation tests/modules tests/workflows` | 5 failed, 1793 passed: пропущенный импорт и строка контракта не в той таблице |
| После исправления | `pytest tests/workflows tests/foundation tests/modules/assignments` | 415 passed |
| Проверки | ruff, `check_arch`, `check_docs` | зелёные |

В браузере на демо-данных локальной базы: список и страница курса на 1280 и 375 px, горизонтальной прокрутки нет.

### Решения
- Прошедшие по окну доступности материалы в списке не показываются
- Лекции и практики без правила доступности, чужой группы и чужого курса не показываются
- Названия берутся из первой строки Markdown, если это заголовок, иначе slug

### Исправлено по пути
`TIME_ZONE` не был задан, и Django показывал время по Чикаго, в том числе на странице выдачи ссылки сброса с подписью «UTC». Задан `UTC`; какой пояс нужен вузу, не решено.

### Не сделано
Лекции открываются в срезе 2, практики в задаче 019: пока это список без переходов.
