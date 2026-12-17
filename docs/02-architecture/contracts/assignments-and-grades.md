# Задания и оценки

## assignments
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| assignment_titles(course, uuids) | вошедший пользователь, только через workflow доступа | названия опубликованных заданий курса: первый заголовок условия, без него slug; условие не отдаётся; без uuids все задания курса | forbidden | WORK-M1A-018 |
| create_series(course, title) | роль content с MFA | новая серия заданий курса; повтор с тем же названием отдаёт прежнюю | validation, forbidden, not_found | AC-010-11 |
| create_assignment(course, series, series_position, slug, kind) | роль content с MFA | задание без версий; серия и позиция указываются вместе | validation, forbidden, not_found, conflict | AC-010-11 |
| publish_version(assignment, statement, engine, template, max_score, max_attempts, expected_number) | роль content | неизменяемая AssignmentVersion; необязательный expected_number защищает от двух версий из одного действия | validation, version_conflict | AC-006-01; AC-010-11 |
| list_series(course) | content с MFA | серии курса | forbidden, not_found | |
| list_assignments(course) | content с MFA | задания курса: адрес, вид, название, серия, позиция, номер текущей версии | forbidden, not_found | |
| version_source(assignment) | content с MFA | параметры задания и исходный текст текущей версии; номер 0, если версии нет | forbidden, not_found | |
| set_late_policy(offering, assignment, mode, params, expected_number) | преподаватель всего потока | новая LatePolicyVersion потока для задания; params по mode: deduction (percent_per_day, max_penalty), cap (cap_percent), manual (пусто) | validation, forbidden, not_found, version_conflict | AC-003-14, 15, 16 |
| late_policies(offering) | преподаватель всего потока | действующие LatePolicyRef заданий потока с номерами версий | forbidden, not_found | AC-003-14 |
| start_attempt(offering, assignment) | студент-владелец | Attempt и среда практики (серия или задание); повторный вызов возвращает незавершённую; без доступа один not_found, при закрытии с попыткой closed | conflict, attempts_exhausted, closed | AC-006-01, 10, 12; AC-009-02, 07; AC-003-11 |
| save_answer(attempt, slot, content, expected_revision) | владелец | новая revision | version_conflict, conflict | AC-009-05; AC-002-08; AC-003-11 |
| hold_database(attempt) | владелец | внутри транзакции вызывающего блокирует попытки с той же базой, пока она меняется; отказ, пока любая из них отправляется | not_found, conflict, submission_pending | AC-006-16 |
| hold_idle_database(environment) | планировщик | внутри транзакции вызывающего блокирует попытки с этой базой; template для одиночного задания, uuid снимка последней принятой отправки для серии, пусто, если отправка идёт или восстановить серию неоткуда; пусто и тогда, когда у незавершённой попытки сохранено время отправки после сбоя платформы | forbidden | AC-006-14, 15 |
| drop_submit_time(attempt, confirmed) | владелец | после подтверждённого запуска SQL стирает время первой отправки у просроченных работ с той же базой, аудит; `confirmed` это показанное студенту последствие, под блокировкой другое даёт conflict; отказ, пока не завершена просроченная отправка с этой базой | not_found, conflict, submission_pending | AC-009-20 |
| accept_submit(attempt, expected_revision, idempotency_key) | владелец | проверки, фиксация времени, Operation; `expected_revision` это сумма ревизий слотов черновика (0 без ответов); файлов в отправке пока нет, они появятся вместе с `storage`; после сбоя платформы при том же черновике срок проверяется по первому принятому запросу (AC-009-20, 21); ключ проваленной операции даёт conflict | closed, too_late, attempts_exhausted, version_conflict, session_open, idempotency_mismatch | AC-009-01, 04, 05, 06, 07, 10, 13, 14, 18, 19, 20, 21, 22; AC-003-08, 09, 13 |
| submit_answer(attempt, slot, content, expected_revision, idempotency_key) | владелец | сохраняет ответ и вызывает accept_submit в одной транзакции; ревизия из формы относится к слоту; повтор с тем же ключом и текстом возвращает ту же операцию | как accept_submit | WORK-M1A-020 |
| complete_submit(operation, manifest) | сервисная роль (роль service без пользователя) | Submission, артефакты code и db_snapshot и SubmissionAccepted в одной транзакции; `manifest` это {"snapshot": uuid}, остальное команда берёт из своих таблиц; снимок должен быть снят в среде этой попытки (иначе not_found); срок, политика и признак опоздания берутся из `submit_terms`, зафиксированных при приёме запроса; повтор по той же операции возвращает ту же Submission | conflict | AC-009-01, 03, 11, 12, 16, 17; AC-002-09, 11 |
| fail_submit(operation, reason) | сервисная роль | попытка снова in_progress, `submit_accepted_at` и хеш черновика остаются; reason это короткий код; при сбое по вине студента (`snapshot_refused`) время запроса и хеш сбрасываются; повтор безопасен | | AC-009-09, 20 |
| can_review(actor, submission) | модули | входит ли отправка в область преподавателя | | AC-010-03, 06; AC-012-02 |
| get_submission(submission) | владелец, преподаватель области | DTO без скрытых данных | | AC-009-04, 08, 12; AC-002-02 |
| get_version(assignment_version) | роль content с MFA, сервисная роль | VersionRef версии задания | not_found, forbidden | AC-010-11 |
| get_statement(offering, assignment) | студент с доступом к цели | StatementRef: условие, движок и число попыток текущей версии | not_found, forbidden | WORK-M1A-019 |
| get_attempt(offering, assignment) | студент-владелец | AttemptView последней своей попытки с условием её версии и черновиками или пусто; закрытое задание остаётся видно | not_found, forbidden | AC-003-11 |
| get_attempt_submission(attempt) | владелец | UUID отправки и признак неподтверждённой отправки после сбоя; без артефактов и технической диагностики | not_found | WORK-M1A-020 |
| late_run_risk(attempt) | владелец | None, `later` или `never`: что изменит запуск SQL после срока; учитываются все неотправленные работы с той же базой; отказ, пока не завершена просроченная отправка с этой базой | not_found, conflict, submission_pending | AC-009-20 |
| series_snapshot(attempt) | владелец | UUID снимка последней принятой отправки серии с этой базой; пусто вне серии и пока отправок нет | not_found | AC-006-16 |
| review_queue(offering, assignment, page) | преподаватель потока с MFA | страница по 50: отправка, студент, задание, время приёма, опоздание; новые сверху; только студенты области | forbidden, not_found, validation | AC-009-12, AC-010-06 |
| review_item(offering, submission) | преподаватель потока с MFA | строка review_queue по одной отправке; чужая и неизвестная дают один not_found | forbidden, not_found | AC-009-04, AC-010-06 |
| review_assignments(offering) | преподаватель потока с MFA | UUID заданий, по которым есть отправки студентов области | forbidden, not_found | AC-009-12 |
| reviewable(submissions) | модули | подмножество отправок из области преподавателя, правило can_review | | AC-010-06 |
| get_grading_terms(submission) | владелец, преподаватель области, сервисная роль | GradingTerms: задание, версия, максимум баллов, время приёма, срок, закреплённая политика опоздания, зачисление, владелец, снимок и закреплённые `engine`, `engine_version` | not_found | AC-010-03, 16, 17 |

Команд изменения и удаления Submission не существует. closed, too_late, attempts_exhausted, session_open это коды conflict.

## assessment
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| publish_criteria(assignment_version, criteria, tests, options) | роль content | неизменяемые CriteriaVersion и TestSet; критерий учебной СУБД это ключ, вес, запрос проверки и эталонный результат, правила сравнения (порядок строк, дубликаты) в `options` | conflict, validation | AC-010-11, 12 |
| published_criteria(assignment_version) | content с MFA | опубликованные ключи, веса и названия без скрытых тестов; пусто, если критериев нет | forbidden | |
| same_criteria(assignment_version, criteria, tests, options) | content с MFA | совпадает ли набор с опубликованным, criteria = None означает отсутствие; нужно для повторной отправки формы, тесты наружу не отдаются | forbidden, validation | |
| start_run(submission) | сервисная роль, повторно преподаватель | AssessmentRun со статусом queued, закреплённый за версией критериев задания отправки; сервису повтор доставки отдаёт тот же запуск; преподаватель создаёт запуск n+1 только после завершённого запуска или технического сбоя; выключатель `ASSESSMENT_ENABLED` | conflict, forbidden, not_found, unavailable | AC-010-01, 09, 13; AC-009-03 |
| record_result(run, outputs) | сервисная роль | `outputs` это исходы по ключам критериев закреплённой версии (`passed`, `timeout`, публичное сообщение); баллы по весам и итог по политике считает команда; CriterionResult и автоматическая ревизия; ручную ревизию не перекрывает | conflict | AC-010-01, 02, 04, 10, 12, 13, 15, 16, 17, 18, 19, 20, 22 |
| record_failure(run, kind) | сервисная роль | technical_failure без ревизии и без оценки; `kind` это короткий код; повтор безопасен; после завершённого запуска conflict | conflict, validation, not_found | AC-010-09 |
| grade_manually(submission, raw_score, reason) | преподаватель области | первая ревизия source manual без запуска, когда оценки нет; `raw_score` от нуля до максимума задания с двумя знаками, штраф и итог по политике, закреплённой за отправкой; причина обязательна; `conflict`, пока проверка в очереди или выполняется; `version_conflict`, если оценка уже есть | forbidden, not_found, validation, conflict, version_conflict | AC-010-03, 06, 07, 08, 09, 14, 15, 16, 17 |
| revise_grade(grade, final_score, reason, expected_number) | преподаватель области | ручная ревизия: итог от нуля до максимума задания с двумя знаками, причина обязательна, исходный балл и штраф переносятся из текущей ревизии; `expected_number` это номер текущей ревизии | forbidden, not_found, validation, version_conflict | AC-010-03, 06, 07, 08, 14 |
| get_result(submission) | владелец, преподаватель области | статус и `failure_kind` последнего запуска, баллы и публичные сообщения по критериям последнего завершённого запуска и текущая оценка; тестов и эталона нет; без запусков и оценки None, оценка без запуска приходит с пустыми номером и статусом | not_found | AC-010-04, 05; AC-002-02 |
| has_published_criteria(submission) | владелец, преподаватель области, сервисная роль | bool: есть ли опубликованные критерии для версии задания, закреплённой за отправкой | not_found | AC-002-02 |
| grade_revisions(submission) | преподаватель области | ревизии оценки, новые сверху: номер, источник, исходный балл, штраф, итог, причина, автор, время; владельцу недоступно | not_found | AC-010-03 |
| review_summaries(submissions) | преподаватель области | по каждой доступной отправке статус последнего запуска и текущий итог; недоступные пропускаются | | AC-010-09 |
| counted_grade(enrollment, assignment) | владелец, преподаватель области | максимум final_score текущих ревизий по оценкам пары, доступным актору; ничего не доступно это None | | AC-010-21 |
| get_checks(run) | только служба | ключи и тексты скрытых проверочных запросов активного запуска; эталона нет | not_found, conflict | AC-010-04, 05 |
| judge(run, results) | только служба | сравнивает результаты запросов с эталоном и возвращает по ключу критерия passed, timeout и общее сообщение без текста СУБД и эталона; сбой инфраструктуры не оценивается | not_found, conflict, validation_error | AC-010-02, 04, 10, 12 |

Эталон `expected` содержит имена `columns` и значения `rows`. Необязательный список `column_types` задаёт тип по позиции столбца. `text` требует текстовый столбец PostgreSQL (text, varchar, bpchar, name, "char") либо текстовые ячейки SQLite и точное совпадение строки. `numeric` требует числовой столбец PostgreSQL (int2, int4, int8, oid, float4, float8, numeric) либо числовые ячейки SQLite (`INTEGER`, `REAL`) и сравнивает конечные десятичные значения, в эталоне допустимы целое или десятичная строка. Для столбцов PostgreSQL тип проверяется и при пустом результате. `null` в значении строки допустим для обоих типов. `null` в списке типов или отсутствие списка сохраняет прежнее сравнение с учётом типа результата runner (включая безтиповые столбцы SQLite).

assessment не зависит от courses и проверяет область преподавателя через assignments.can_review.

## Расчёт штрафа
Чистая функция от raw_score, max_score, submitted и due времени и LatePolicyVersion. Формулы в [модели данных](../data-model/assignments-and-grades.md). Покрывается property-based или табличными тестами по AC-010-16, 17, 18, 19, 20, 22.
