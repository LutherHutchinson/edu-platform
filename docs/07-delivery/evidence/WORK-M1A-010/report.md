# WORK-M1A-010 — отчёт

## Срез 1: серии, задания, версии, get_course и get_template
Изменено: новое приложение `src/modules/assignments/` (модели, `create_series`, `create_assignment`, `publish_version`, миграции 0001 и 0002 с grants), `courses.queries.get_course`, `environments.queries.get_template` и `TemplateRef`, константа `ASSIGNMENT` в аудите, `INSTALLED_APPS`, контракты (`create_series`, `create_assignment`, `get_course`, `get_template`), `tests/foundation/test_contracts.py` (модуль assignments, отложенные команды срезов 2 и 3), очистка таблиц в `tests/conftest.py`, тесты `tests/modules/assignments/`, `test_get_course.py`, `test_get_template.py`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/assignments ...` | ModuleNotFoundError: нет `modules.assignments` |
| GREEN | `pytest tests/modules/assignments tests/modules/courses/test_get_course.py tests/modules/environments/test_get_template.py tests/foundation` | 112 passed после правки grants-теста |
| Полный набор | `pytest tests` | 1253 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-ASG-01..08 (создание серии и задания, роль content с MFA, отказ admin, teacher, студенту, content без MFA и гостю, номер версии +1 и переключение `current_version`, engine из шаблона и несовпадение, лимиты, повтор slug и позиции, гонка публикаций, сбой аудита, права `edu_app` без UPDATE версий и без DELETE).

## Решения и отклонения
- `grants`: у задания обновляются только `current_version` и `updated_at`; версии и серии неизменяемы
- Аудит `assignment.version_published` без текста условия
- Ошибка в grants-тесте при RED-написании: шаблон создаётся до `SET LOCAL ROLE edu_app`, потому что у роли нет INSERT на шаблоны

## Не сделано и риски
- Политика опоздания и `start_attempt`, `save_answer`: срезы 2 и 3
- Лимиты (условие 100 000 знаков, 50 слотов) не продуктовые, OQ-W17
- Независимое ревью: по вашему запросу
