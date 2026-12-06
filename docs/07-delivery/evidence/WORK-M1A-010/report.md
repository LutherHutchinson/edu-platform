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
- `start_attempt` и `save_answer`: срез 3 (ниже)
- Лимиты (условие 100 000 знаков, 50 слотов) не продуктовые, OQ-W17
- Независимое ревью: по вашему запросу

## Срез 2: политика опоздания
Изменено: `LatePolicyVersion` и `LatePolicyRef`, `set_late_policy`, `VersionConflict` в `src/modules/assignments/`, миграции 0003 (модель с проверкой параметров по режиму) и 0004 (grants: SELECT и INSERT), `courses.queries.offering_course`, константа `LATE_POLICY` в аудите, контракты и модель данных, `tests/foundation/test_contracts.py` (`set_late_policy` выходит из отложенных), `make_offering(course=...)` в `tests/course_support.py`, тесты `test_late_policy*.py` и grants-тест.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/assignments/test_late_policy.py` | ImportError: нет `VersionConflict` и `set_late_policy` |
| GREEN | `pytest tests/modules/assignments` | 83 passed |
| Полный набор | `pytest tests` | 1294 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-ASG-09..13 (три режима, границы 0 и 100, лишние и недостающие параметры, float, bool, строка, больше двух знаков, чужой поток, преподаватель одной группы, роли, чужое задание, версия 2 при неизменной версии 1, неверный и пустой `expected_number`, независимость потоков и заданий, сбой аудита, гонка двух правок, права `edu_app` без UPDATE и DELETE).

## Решения и отклонения
- Политику меняет только преподаватель всего потока (назначение без группы); преподаватель одной группы получает forbidden. Паспорт говорил «на весь поток или всех групп»; перечисление всех групп не реализовано, это проще и безопаснее
- Задание должно принадлежать курсу потока, иначе not_found
- Причина в аудите фиксированная, в команде её нет (контракт без `reason`)

## Срез 3: попытки и черновики
Изменено: `Attempt`, `AttemptAnswer`, `AttemptRef`, `AnswerRef`, `start_attempt`, `save_answer`, исключения `Closed` и `AttemptsExhausted` в `src/modules/assignments/`, миграции 0005 (модели) и 0006 (grants), `courses.queries.course_of`, тип цели `assignment` в `courses/access.py`, константа `ATTEMPT` в аудите, контракты, модель данных, `foreign-keys.yaml` (`Attempt.enrollment` заменён на `user` и `offering`, добавлен `LatePolicyVersion.offering`), `tests/foundation/test_contracts.py`, тесты `test_attempts*.py`, `test_course_of.py`, grants-тест, помощники `attempt_setup` и `open_assignment`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/assignments/test_attempts.py` | ImportError: нет `Attempt` и `AttemptsExhausted` |
| GREEN | `pytest tests/modules/assignments tests/modules/courses/test_course_of.py` | 131 passed после правки grants-теста |
| Полный набор | `pytest tests` | 1342 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-ASG-14..26 (первая попытка и среда из шаблона версии, гонка двух стартов, общая среда серии, повтор, единый not_found без доступа, чужой курс и неопубликованное задание, лимит попыток, ревизии слотов, лимиты и невалидный ввод, гонка записей, закрытие с сохранением черновика, перевод в другую группу, чужая и отправленная попытка, аудит без ответов, сбой аудита, права `edu_app`).

## Решения и отклонения
- `edu_app` получает UPDATE на `status` и `updated_at` попытки: без него `SELECT ... FOR UPDATE`, который сериализует записи по попытке, не выполняется
- Записи ответов блокируют строку попытки: гонки одного слота и лимит 50 слотов решаются одной блокировкой
- Незавершённая попытка при закрытом задании: `start_attempt` даёт closed, а не возвращает попытку
- Публичного чтения черновика нет (в паспорте его нет); тесты читают модель. Запрос чтения понадобится задаче отправки или интерфейсу
- Лимит ответа считается в байтах UTF-8 (1 МБ)

## Не сделано и риски
- `submit_*` поля `Attempt` не созданы: их добавит задача отправки
- Независимое ревью: по вашему запросу
