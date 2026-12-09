# Задания и оценки

## assignments
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| AssignmentSeries | course, title | задания серии делят одну среду студента | AC-006-12 |
| Assignment | course, series, series_position, slug, kind, current_version | unique course и slug; unique series и series_position; kind: graded, trainer | |
| AssignmentVersion | assignment, number, statement, engine, engine_version, environment_template, max_score, max_attempts | неизменяема после публикации; unique assignment и number | AC-006-01; AC-009-07 |
| LatePolicyVersion | offering, assignment, number, mode, percent_per_day, max_penalty, cap_percent, set_by | неизменяема; unique offering, assignment и number; mode: deduction, cap, manual; параметры заполнены строго по mode, проценты 0–100 | AC-003-14, 15, 16 |
| Attempt | assignment, assignment_version, user, offering, number, status, environment, submit_accepted_at, submit_content_hash, submit_operation, submit_key, submit_terms | assignment дублируется ради ограничений и совпадает с версией; unique user, offering, assignment и number; одна незавершённая на user, offering и assignment; status: in_progress, submitting, submitted; submit_key это ключ идемпотентности принятого запроса отправки, по нему повтор находит свою Operation, а другой ключ получает conflict | AC-009-02, 07, 13, 14; AC-002-08 |
| AttemptAnswer | attempt, slot, content, revision | unique attempt и slot; сохранение только с ожидаемой revision | AC-009-05; AC-003-11 |
| Submission | attempt, idempotency_key, payload_hash, accepted_at, enrollment, engine, engine_version, manifest, deadline, due_at, cutoff_at, late_policy, is_late | неизменяема; attempt уникален; unique attempt и idempotency_key; enrollment (uuid зачисления на момент приёма) пуст только у записей до WORK-M1A-003 | AC-009-01, 08, 13, 14, 17 |
| SubmissionArtifact | submission, kind, manifest_entry | неизменяема; kind: code, file, db_snapshot | AC-009-12 |

Отправка идёт в три шага:
1. Транзакция: блокировка Attempt, проверка прав, версии черновика, срока и числа попыток; запись submit_accepted_at и Operation, статус submitting.
2. Вне транзакции: заморозка записи в среду, снимок, манифест.
3. Транзакция: Submission, SubmissionArtifact, статус submitted, SubmissionAccepted в outbox.

Сбой на шаге 2 возвращает in_progress без Submission. submit_accepted_at сохраняется для повторов операции и после её окончательного сбоя по вине платформы, пока submit_content_hash совпадает с черновиком и файлами (AC-009-11, 20, 21).

## assessment
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| CriteriaVersion | assignment_version, criteria, comparison_options, checksum | неизменяема; одна на AssignmentVersion | AC-010-11, 12 |
| TestSet | criteria_version, manifest | неизменяем; студенческим ролям и runner с решением недоступен | AC-010-05 |
| AssessmentRun | submission, number, criteria_version, status, execution_job, failure_kind | unique submission и number; status: queued, running, completed, technical_failure (running в M1a не ставится) | AC-010-01, 09, 13 |
| CriterionResult | run, criterion_key, passed, score, public_message | unique run и criterion_key; без эталона и тестовых данных | AC-010-04 |
| Grade | submission, enrollment, assignment, current_revision | submission уникален; enrollment и assignment (uuid) нужны, чтобы найти оценки пары для зачётной; ссылки на другие модули это uuid без внешних ключей | AC-010-14 |
| GradeRevision | grade, number, source, run, raw_score, penalty_percent, final_score, reason, author | только добавление; номера растут по максимуму, текущая указана в Grade; raw_score и штраф хранятся с шестью знаками, итог считается по неокруглённому баллу; unique grade и number; run уникален; source: auto, manual; для manual обязательны reason и author | AC-010-03, 07, 13, 15 |

Remark в M1a не создаётся: замечания нужны проекту (M1b).

## Расчёт итога
Просрочка и версия политики берутся из Submission.

| mode | final_score |
|---|---|
| не просрочено | raw |
| deduction | raw × (1 − min(days × percent_per_day, max_penalty) / 100) |
| cap | min(raw, max_score × cap_percent / 100) |
| manual | raw: просроченная отправка возможна только по личному продлению |

final_score округляется до двух знаков, половина вверх; промежуточные значения не округляются (AC-010-22).

days: число начатых суток после due_at. Для cap в penalty_percent пишется 0, потолок восстанавливается по версии политики.

Зачётная попытка не хранится: это максимальный final_score действующих ревизий по паре enrollment и задание (AC-010-21).

Текущей остаётся ручная ревизия, даже если позже пришла автоматическая (AC-010-15).

## Ограничение
Исправление ошибки в тестах требует новой AssignmentVersion и не перепроверяет старые отправки автоматически: их исправляют ручной ревизией.
