# Workflows

Лежат вне предметных приложений и вызывают только их публичные команды и запросы. Если все шаги меняют только платформенную БД, они идут одной транзакцией.

## Сброс пароля преподавателем
0. identity.find_account по email; неизвестный email, студент вне области и сотрудник дают один not_found (AC-001-20)
1. courses.teaches по зачислениям студента и его текущей группе
2. identity.issue_password_reset (аудит внутри); admin выдаёт ссылку сотруднику без шага 1

Код: пакет `src/workflows/`, вызывает только публичный слой модулей.

## Открытие материала
1. Лекция: courses.check_access по зачислению и группе, цель lecture
2. knowledge.get_lecture по uuid; лекция должна принадлежать курсу потока (courses.course_of), иначе тот же not_found
2a. Статья справочника: любое активное зачисление (courses.my_offerings), без расписания, затем knowledge.get_article (решение WORK-M1A-018)
3. Вложения выдаются тем же путём, когда появится storage (AC-003-04; AC-004-06)

Код: `src/workflows/materials.py`, `open_lecture(actor, offering, lecture)` и `open_article(actor, article)`.

## Сброс среды
1. Для задания серии: assignments находит последнюю принятую отправку серии и её снимок (OQ-W23)
2. environments.reset с этим снимком, а без него с шаблоном (AC-006-16)

## Запуск SQL
1. Для задания: assignments проверяет попытку, courses.check_access проверяет доступность (AC-003-11; AC-007-06)
2. execution.run вне транзакции вызывает runner; ожидание по WORK-ADR-001
3. Веб-ответ 200 с результатом или 202 с execution_id

| Метод и путь | Тело | Ответ | Сценарии |
|---|---|---|---|
| POST /sql/executions | environment, generation, sql, session; заголовок Idempotency-Key | 200 или 202 | AC-007-01, 02, 13, 14, 15 |
| GET /sql/executions/{uuid} | | статус и результат | AC-007-02, 06 |
| POST /sql/executions/{uuid}/cancel | | статус | AC-007-10 |
| POST /sql/sessions, DELETE /sql/sessions/{uuid} | environment, generation | сессия | AC-007-03, 12 |

Запросы идут с сессионной cookie и CSRF-токеном. Это весь HTTP API M1a, остальное обслуживают страницы Django и HTMX.

## Отправка работы
| Шаг | Действие | При сбое |
|---|---|---|
| 1 | assignments.accept_submit в транзакции; открытая транзакция в SQL-сессии даёт session_open (AC-009-22) | ничего не изменено |
| 2 | environments.freeze, ожидание текущих запусков, закрытие сессий | fail_submit, unfreeze |
| 3 | environments.snapshot и storage.seal вне транзакции | fail_submit, unfreeze, незапечатанное удаляется очисткой |
| 4 | assignments.complete_submit | повтор шага с тем же манифестом |
| 5 | environments.unfreeze | повторяется до успеха |

Запись в среду во время снимка отклоняется (AC-009-15). Worker перед каждым шагом читает состояние Operation, поэтому повторная доставка продолжает с незавершённого шага (AC-009-16). Перевод студента не прерывает операцию: срок зафиксирован на шаге 1 (AC-002-11).

## Проверка
1. Потребитель SubmissionAccepted: operations.once, assessment.start_run
2. environments.check_copy: ждёт копию кластера проверок, начатую позже готовности снимка, затем create_check_copy из него, своя среда на каждую доставку
3. execution.run с решением в копии; тесты и эталон остаются в доверенном worker, в runner уходит только SQL
4. assessment.record_result или record_failure; копия удаляется

Пока критериев нет, операция остаётся в unknown и сверка отвечает undetermined; после публикации критериев проверка идёт сама. Первый запуск принадлежит операции отправки, запуск n+1 своей операции: старая операция чужой запуск не берёт. Обработчик, у которого перехватили операцию, запуску сбой не записывает: перед записью он проверяет владение пульсом.

Превышение лимита времени решением это результат решения, недоступность runner или кластера это technical_failure (AC-010-09, 10).

## Очистка неактивных сред
environments.archive_idle по расписанию. Открытие задания во время очистки получает состояние archiving и ждёт, затем восстановление (AC-006-14, 17).
