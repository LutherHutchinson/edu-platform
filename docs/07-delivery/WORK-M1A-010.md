# WORK-M1A-010 — Задания, версии и черновики

Статус: принят владельцем 2026-12-06 вместе с решениями 1-7 как рекомендовано. Идентификатор временный.

- Релиз: M1a. Владелец: владелец проекта, исполнитель: агент
- Применимые инструкции: [AGENTS.md](../../AGENTS.md), локальных нет
- Версии спецификаций: `main`, `HEAD` после PR 13
- Предусловия из бэклога выполнены: [WORK-M1A-009](WORK-M1A-009.md)

## Цель
Появляется модуль `assignments`: контент-роль публикует версии заданий, преподаватель задаёт политику опоздания, студент открывает задание, получает свою среду и сохраняет черновик ответа. Сроки (WORK-M1A-009) получают настоящую сущность задания вместо произвольного UUID. Отправка (`accept_submit`, `Submission`) остаётся за WORK-M1A-002.

## Декомпозиция по сценариям
| Сценарии | Что нужно | Где |
|---|---|---|
| AC-006-01, 10, 12 (среда при открытии задания, одна на серию) | `start_attempt`, `environments.ensure` | эта задача |
| AC-003-14, 15 (политика опоздания, проверка процентов) | `LatePolicyVersion`, `set_late_policy` | эта задача |
| AC-003-11 (закрытое задание, черновик сохранён) | `check_access` по цели `assignment`, `save_answer` | эта задача |
| AC-009-05 (версия черновика) в части `save_answer`; AC-009-07 (число попыток) в части `start_attempt`; AC-002-08 (черновик после перевода) | Attempt, AttemptAnswer | эта задача; отказ при отправке в 002 |
| AC-003-16, AC-009-01..04, 06, 08..22 | Submission, `accept_submit` | WORK-M1A-002 |
| `execution.run` отклоняет запуск в закрытом задании | связка execution и assignments | workflow позже; здесь только отказ `start_attempt` и `save_answer` |

## Требования и контракты
- AC-003-11, 14, 15 из [WORK-FR-003](../01-product/acceptance/m1a/WORK-FR-003.md); AC-006-01, 10, 12 из [WORK-FR-006](../01-product/acceptance/m1a/WORK-FR-006.md); AC-009-05, 07 в части попыток и черновика; AC-002-08
- [Контракты](../02-architecture/contracts/assignments-and-grades.md): раздел assignments
- [Модель данных](../02-architecture/data-model/assignments-and-grades.md): AssignmentSeries, Assignment, AssignmentVersion, LatePolicyVersion, Attempt, AttemptAnswer
- [Метод разработки](../05-development/development-method.md), [security](../02-architecture/security.md)

## Модули
| Модуль | Профиль | Используемые зависимости | Объём |
|---|---|---|---|
| assignments (новое приложение, есть в реестре) | L3 | courses, environments, audit, identity | серии, задания, версии, политика опоздания, попытки, черновики |
| courses | L3 | academic_structure, identity, audit | тип цели `assignment`, запросы `get_course` и `course_of` |
| environments | L3 | operations, audit | запрос `get_template` |

## Границы
Входит: приложение `assignments` и его модели, миграции и grants без DELETE; команды `create_series`, `create_assignment`, `publish_version`, `set_late_policy`, `start_attempt`, `save_answer`; перечисленные запросы в `courses` и `environments`; аудит.

Не входит:
- `Submission`, `SubmissionArtifact`, `accept_submit`, `complete_submit`, `fail_submit`, `can_review`, `get_submission` (002); оценки и критерии (003)
- `notebooks`, `storage` (зависимости из реестра не используются в M1a)
- запрет запуска SQL в закрытом задании на стороне `execution`
- страницы, HTTP API, оформление; тренажёр как отдельное поведение (`kind` хранится, поведения нет)
- перезапись ранее опубликованной версии; удаление

## Дополнения к контрактам
Принимаются вместе с паспортом и вносятся в документы до кода. `actor` первым аргументом получает каждая команда и запрос.

| Модуль | Команда или запрос | Кто | Смысл и ошибки |
|---|---|---|---|
| assignments | create_series(course, title) | роль content с MFA | серия заданий курса; validation, not_found |
| assignments | create_assignment(course, series, series_position, slug, kind) | роль content с MFA | задание курса; `series` и позиция вместе или оба пусты; validation, conflict (slug, позиция), not_found |
| assignments | publish_version(assignment, statement, engine, template, max_score, max_attempts) | роль content с MFA | как в контракте; возвращает `VersionRef` с номером, `Assignment.current_version` переключается; validation, not_found |
| assignments | set_late_policy(offering, assignment, mode, params, expected_number) | преподаватель области потока | в контракт добавлены `offering` и `expected_number` (решение 4); `params` по `mode`: deduction (percent_per_day, max_penalty), cap (cap_percent), manual (без параметров); validation, forbidden, not_found, version_conflict |
| assignments | start_attempt(offering, assignment) | студент-владелец | `enrollment` заменяется на `offering` и актора (как `check_access`, решение 2); возвращает `AttemptRef`; повтор отдаёт незавершённую попытку; closed, attempts_exhausted, not_found |
| assignments | save_answer(attempt, slot, content, expected_revision) | студент-владелец | новая revision слота; version_conflict, closed, not_found, validation |
| courses | get_course(course) | роль content, admin | `CourseRef`; not_found |
| courses | course_of(offering) | студент с активным зачислением, преподаватель потока | uuid курса потока; не зачислен и чужой поток дают один not_found |
| environments | get_template(template) | роль content, admin | `TemplateRef(uuid, engine, engine_version)`; not_found |
| courses | тип цели `assignment` в `Target` | | рядом с `resource`; правила доступности и `check_access` работают для него без других изменений |

## Решения владельца
Приняты 2026-12-06 как рекомендовано.

1. **Новое Django-приложение `assignments`** (есть в реестре на 20 приложений). Рекомендую создать. Принимается ли
2. **Попытка привязана к студенту и потоку, а не к Enrollment.** В модели `Attempt.enrollment`; Enrollment внутренний для `courses`, поэтому храним `user` и `offering` (в обоих случаях пара однозначна) и убираем FK в `foreign-keys.yaml`. Рекомендую так, как в `check_access`. Принимается ли
3. **Недостающие команды.** Контракт не содержит создания серии и задания, а `publish_version` принимает уже существующее задание. Добавляю `create_series` и `create_assignment` (таблица выше). Принимается ли
4. **Политика опоздания на уровне потока.** `LatePolicyVersion` в модели без потока, а преподаватель имеет область по потоку и группе. Рекомендую хранить политику на пару (поток, задание) с `expected_number` для защиты от одновременных правок и менять только преподавателю области потока (на весь поток или всех групп). Тогда в модель добавляется `offering`. Альтернатива: политика на задание курса без потока, менять может только admin. Это академическое правило, выбор ваш
5. **Что значит `closed`.** Если у студента есть попытка задания, а `check_access` по цели `assignment` отказывает (правило закрыто или вне интервала), `start_attempt` новой попытки и `save_answer` дают conflict `closed`, черновик остаётся и читается; без попытки отказ один и тот же `not_found`. Рекомендую так: ничего не раскрывается студенту без доступа. Принимается ли
6. **Среда при открытии.** `start_attempt` вызывает `environments.ensure(kind=practice, scope=серия или задание, template=шаблон версии)`; задания одной серии получают одну базу. Шаблон другого задания серии игнорируется. Рекомендую так. Принимается ли
7. **Параметры по умолчанию.** `max_attempts` не меньше 1, `max_score` положительный, `statement` до 100 000 знаков, ответ слота до 1 МБ, слотов не больше 50 на попытку. Значения консервативные, не продуктовые. Принимается ли

## Правила среза
- Создавать серии, задания и версии может пользователь с ролью `content` и MFA; admin, teacher и студент получают forbidden
- Версия неизменяема; номер растёт на 1; `current_version` переключается атомарно; параллельные публикации получают разные номера (уникальное ограничение и повтор в транзакции)
- `engine` и версия берутся из шаблона, не из запроса; поле `engine` в команде должно совпасть с шаблоном (иначе validation)
- Политика опоздания: mode из deduction, cap, manual; проценты числа от 0 до 100 включительно, лишние параметры для режима запрещены; новая версия получает номер на 1 больше последней по (поток, задание); `expected_number` как в `set_deadline`
- `start_attempt`: доступ студента по `check_access` (цель `assignment`) и задание принадлежит курсу потока (`course_of`); если есть незавершённая попытка, она возвращается; иначе создаётся попытка с номером на 1 больше при условии, что предыдущие отправлены и номер не больше `max_attempts` (иначе attempts_exhausted); одновременные первые вызовы создают одну попытку (одна незавершённая на студента, поток и задание); среда создаётся при первом обращении, номер поколения и движок фиксируются в среде
- `save_answer`: только владелец незавершённой попытки; слот 1 строка из букв, цифр и дефиса; первая запись с пустым `expected_revision`, далее ревизия слота; неверная даёт version_conflict; закрытое задание даёт closed
- Попытка в статусе submitting или submitted не принимает ответы (conflict)
- Аудит: `assignment.version_published`, `late_policy.set`, `attempt.started`; ответы студента в аудит не пишутся
- Время только серверное UTC

## Разрешённые пути
- `src/modules/assignments/` (новое), `src/modules/courses/`, `src/modules/environments/` (queries и contracts), `src/config/` (INSTALLED_APPS)
- `tests/`: новые тесты; в `tests/foundation/test_contracts.py` assignments входит в список проверяемых модулей, остальные команды раздела остаются отложенными
- `docs/07-delivery/`, `docs/07-delivery/backlog.yaml`
- `contracts/assignments-and-grades.md`, `contracts/access-and-course.md`, `contracts/runtime-and-files.md`, `data-model/assignments-and-grades.md`, `docs/02-architecture/foreign-keys.yaml`: только дополнения из паспорта

Запрещено: менять `AGENTS.md`, `CLAUDE.md`, принятые сценарии, реестры архитектуры (кроме `foreign-keys.yaml` по решению 2) и пороги гейтов; ослаблять существующие тесты; добавлять зависимости; push без разрешения.

## Предусловия
- Паспорт принят владельцем: выполнено 2026-12-06
- WORK-M1A-009 влита в `main` (PR 13): выполнено

## Порядок срезов
Каждый срез: RED, GREEN, REFACTOR, отдельные коммиты.

| Срез | Содержимое | Сценарии |
|---|---|---|
| 1 | приложение, серии, задания, версии, `get_course`, `get_template` | F-ASG-01..08 |
| 2 | политика опоздания | F-ASG-09..13 |
| 3 | тип цели `assignment`, `course_of`, `start_attempt`, `save_answer`, среда | F-ASG-14..26 |

## Сценарии
ID `F-ASG-*` действуют только внутри этой задачи. Тип: P позитивный, N негативный, B пограничный, C конкурентный.

| ID | Тип | Given | When | Then |
|---|---|---|---|---|
| F-ASG-01 | P | Роль content с MFA, курс, шаблон | create_series, create_assignment, publish_version | Версия 1, движок и версия из шаблона, `current_version` = 1, аудит (AC-006-01) |
| F-ASG-02 | N | admin, teacher без права content, студент, content без MFA | create_*, publish_version | forbidden, ничего не создано |
| F-ASG-03 | N | Неизвестный курс или шаблон; повторный slug; позиция серии занята; серия из другого курса | create_*, publish_version | not_found или conflict или validation |
| F-ASG-04 | N | max_score не больше нуля, max_attempts меньше 1, пустое условие, engine не совпал с шаблоном | publish_version | validation |
| F-ASG-05 | P | Версия 1 опубликована | publish_version снова | Версия 2, версия 1 не изменена, `current_version` = 2 |
| F-ASG-06 | C | Задание без версий | Две одновременные публикации | Версии 1 и 2, дублей и потерь нет |
| F-ASG-07 | N | Приложение под `edu_app` | UPDATE условия версии, DELETE версии и задания | Отказ прав; `current_version` обновляется |
| F-ASG-08 | N | Сбой записи аудита | publish_version | Версии нет |
| F-ASG-09 | P | Преподаватель потока | set_late_policy deduction, cap, manual | Версия 1 с параметрами, аудит (AC-003-14) |
| F-ASG-10 | N | Процент меньше 0 или больше 100; лишние параметры; чужой режим | set_late_policy | validation, версий нет (AC-003-15) |
| F-ASG-11 | N | Чужой поток, чужая группа, студент, роль без teacher | set_late_policy | not_found; forbidden |
| F-ASG-12 | P | Политика версии 1 | set_late_policy с верным `expected_number` | Версия 2, версия 1 неизменна; неверный номер даёт version_conflict |
| F-ASG-13 | C | Версия 1 | Две одновременные правки | Одна применена, вторая version_conflict |
| F-ASG-14 | P | Студент зачислен, цель открыта группе | start_attempt вне серии | Попытка 1 in_progress, среда создана из шаблона версии (AC-006-01) |
| F-ASG-15 | C | Те же условия | Два одновременных start_attempt | Одна попытка, одна среда (AC-006-10) |
| F-ASG-16 | P | Два задания одной серии | start_attempt для второго после первого | Та же среда (AC-006-12) |
| F-ASG-17 | P | Незавершённая попытка | start_attempt снова | Возвращается та же попытка |
| F-ASG-18 | N | Нет зачисления, чужая группа, нет правила, заявка pending | start_attempt | not_found, один и тот же ответ |
| F-ASG-19 | N | Задание другого курса | start_attempt | not_found |
| F-ASG-20 | N | Все попытки отправлены, число равно max_attempts | start_attempt | attempts_exhausted (AC-009-07) |
| F-ASG-21 | P | Попытка | save_answer пустая revision, затем верная | revision 1, 2; прежний ответ заменён, история не нужна |
| F-ASG-22 | N | Устаревшая revision; слот неверного вида; ответ больше лимита | save_answer | version_conflict; validation (AC-009-05) |
| F-ASG-23 | C | Revision 1 | Две одновременные записи с revision 1 | Одна применена, вторая version_conflict |
| F-ASG-24 | B | Преподаватель закрыл задание, у студента есть попытка | save_answer, start_attempt новой попытки | closed, черновик остался и читается (AC-003-11) |
| F-ASG-25 | B | Студент переведён в другую группу с другим интервалом | save_answer | Черновик сохранён, доступ по правилам новой группы (AC-002-08) |
| F-ASG-26 | N | Чужая попытка, неизвестная; попытка в статусе submitted | save_answer | not_found; conflict |

## Тесты и RED/GREEN
- pytest и pytest-django на настоящем PostgreSQL 18; конкурентные сценарии на отдельных соединениях; среда в срезе 3 создаётся настоящим `environments.ensure` (провижининг операциями в тестах не выполняется, как в 012)
- Test-first для всех сценариев; для каждого среза сохраняются команда, exit code и причина RED, затем GREEN
- Права `edu_app` на новые таблицы проверяются под ролью приложения
- Доказательства: `docs/07-delivery/evidence/WORK-M1A-010/`, данные синтетические

## Модель угроз и инварианты
- Противник: студент, читающий или меняющий чужое задание и попытку; преподаватель чужого потока; параллельные публикации и правки
- Вне модели: владелец БД, суперпользователь, содержание условий заданий
- Инварианты: default deny; версия задания неизменяема; один студент одна незавершённая попытка на задание и поток; черновик не пропадает при закрытии задания и переводе; ответ изменяется только по ожидаемой ревизии; отказ без доступа один и тот же; в аудите нет текста ответов
- Критерии G1 срез не затрагивает

## Stop conditions
- [Общие](../05-development/agent-governance/stop-conditions.md)
- Нужен модуль, зависимость или команда контракта сверх названных
- Требуется академическое правило, которого нет в сценариях и в разделе «Правила среза»

## Ревью и приёмка
- Независимое ревью отдельным агентом по запросу владельца, [чек-лист](../05-development/agent-governance/review-checklist.md)
- Блокируют: доступ к чужому заданию, попытке или среде; изменение опубликованной версии; потеря ответа при гонке; различимые отказы; текст ответов в аудите
- Отчёт по [шаблону](../05-development/agent-governance/completion-template.md)

## Открытые вопросы
Не блокируют срез.
- Срок и `effective_deadline` в `start_attempt` не проверяются (отправка в 002)
- Поведение черновика после закрытия потока (`CourseOffering.status`)
- Нужны ли `notebooks` и `storage` в зависимостях M1a
