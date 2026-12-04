# Модель данных и ER-диаграмма
Статус: проект v0.1 для согласования. Основание: Техническое задание и брифы разработчика и дизайнера, редакции Django. Все новые идентификаторы, схемы, сроки и технические контракты ниже — проектные решения, а не утверждённые нормы. При конфликте действует согласованное ТЗ.

## 1. Правила
UUID PK для внешних объектов; timestamptz UTC, timezone курса для отображения и квоты; numeric для баллов, не float. FK с PROTECT для истории, CASCADE только для временных зависимостей. Не хранить секреты учебных БД в открытом виде. Основная БД хранит метаданные; учебные таблицы живут отдельно. Все поля ниже — логическая схема, не готовые миграции.
```mermaid
erDiagram
 USER ||--o{ ENROLLMENT : joins
 COURSE_RUN ||--o{ STREAM : contains
 STREAM ||--o{ GROUP : contains
 GROUP ||--o{ ENROLLMENT : includes
 USER ||--o{ ROLE_GRANT : receives
 COURSE_RUN ||--o{ LESSON_ACCESS : schedules
 ASSIGNMENT ||--o{ CONTENT_VERSION : versions
 ENROLLMENT ||--o{ ATTEMPT : works
 CONTENT_VERSION ||--o{ ATTEMPT : pins
 ENROLLMENT ||--o| PROJECT : owns
 TOPIC ||--o{ PROJECT : assigned
 PROJECT ||--|| WORKSPACE : uses
 WORKSPACE ||--o{ CHECKPOINT : saves
 WORKSPACE ||--o{ EXECUTION : runs
 ATTEMPT ||--o| SUBMISSION : submits
 SUBMISSION ||--o{ REVIEW : checks
 SUBMISSION ||--o{ GRADE_REVISION : grades
 SUBMISSION ||--o{ REMARK : requires
 SUBMISSION ||--o{ COMPETENCY_EVIDENCE : proves
 USER ||--o{ AI_REQUEST : asks
```
## 2. Словарь сущностей
| Сущность | Ключевые поля и ограничения |
|---|---|
| User | id, email unique case-insensitive, password_hash, status, email_verified_at |
| RoleGrant | user_id, role, scope_type, scope_id; unique tuple; scope проверяется сервисом; global только для admin/content |
| Session | user_id, session_key_hash, expires_at, revoked_at, mfa_verified_at |
| CourseRun | discipline_id, academic_year, timezone, status, grading_policy_version_id |
| Stream / Group | course_run_id / stream_id, name; уникальность имени в родителе |
| Enrollment | user_id, course_run_id, group_id, status; unique(user,run); перевод меняет group_id, не PK |
| Invitation | group_id, token_hash unique, enabled, expires_at nullable, max_uses nullable, use_count |
| Assignment | course_run_id nullable для тренажёра, kind, stable_key, semester, category, max_points |
| ContentVersion | assignment_id, version, manifest_key, checksum, published_at; unique(assignment,version); immutable после публикации |
| LessonAccess | group_id, assignment_id, opens_at, due_at, suspended; unique(group,assignment) |
| LessonProgress | enrollment_id, assignment_id, content_version_id, evidence, completed_at |
| Attempt | enrollment_id, assignment_id, content_version_id, workspace_id, attempt_no, kind, status; unique(enrollment,assignment,attempt_no) |
| Topic | course_run_id, domain, title, enabled; места через TopicSlot(group_id,topic_id,slot_no) |
| Project | enrollment_id unique, topic_slot_id unique, workspace_id unique, status |
| Workspace | owner_enrollment_id, mode, database_locator, secret_ref, generation, state; проектная БД постоянна |
| Script / FileAsset | workspace_id, name, revision, object_key, checksum, size; immutable revision |
| Execution | workspace_id, actor_id, kind, state, started_at, ended_at, result_key, error_code, correlation_id |
| Checkpoint | workspace_id, generation, manifest_key, checksum, reason, created_by, created_at |
| TransferPlan | source_id, target_id, source_generation, target_generation, manifest, expires_at, state |
| Submission | attempt_id unique, checkpoint_id, content_version_id, manifest_key, submitted_at; immutable |
| Review | submission_id, kind AUTO/EXPERT, state, reviewer_id nullable, criteria_version, report_key |
| GradeRevision | submission_id, revision_no, points, max_points, reason, actor_id, confirmed_at; unique(submission,revision_no); append-only |
| Remark | submission_id, criterion_id, mandatory, resolution_type, state, resolved_at, evidence_key |
| CompetencyEvidence | enrollment_id, submission_id, competency_id, map_version, score, critical_pass; unique(submission,competency,map_version) |
| GradingPolicyVersion | course_run_id, semester, weights, thresholds, effective_at; immutable, сумма весов 100% |
| ExamAttempt | enrollment_id, exam_id, attempt_no, format, variant_version, started_at, deadline_at, state; unique(enrollment,exam,attempt_no) |
| AIRequest | user_id, context_id, content_version_id, level nullable, request, response, state, quota_day |
| AIQuota | user_id, local_day, reserved, consumed, limit; unique(user,local_day); неотрицательные счётчики |
| Article / Bookmark / Note | версия статьи; user_id и target_id; заметка приватна |
| Announcement / Notification | audience scope, publish_at, expires_at; notification user_id, read_at, target, dedupe_key |
| AuditEvent | actor_id, action, target_type/id, scope, old/new redacted, reason, occurred_at; append-only |
| OutboxEvent / Operation | event_id unique, payload, state, retries; operation owner, idempotency_key, request_hash, state, error |

## 3. Инварианты и индексы
Одна официальная сдача на Attempt; новая пересдача только по разрешённому основанию, не повтор обычной сдачи. Балл 0..max_points; закрытие замечаний не создаёт ревизию оценки. Статусы оценки и закрытия независимы. Уникальный TopicSlot исключает двойное назначение; при случайном распределении блокировать свободные места и фиксировать результат. Проверять принадлежность group к course_run и workspace к enrollment в транзакции. Индексы: enrollment(group,status), lesson_access(group,opens_at), attempt(enrollment,assignment), review(state,submission), execution(workspace,created_at), notification(user,read_at), audit(scope,occurred_at), outbox(state,next_attempt_at). Партиционирование журналов — после замеров. Хранение/удаление по утверждённой политике, юридические удержания отдельно. Файлы снимков защищены от перезаписи; удаление только регламентной процедурой.
