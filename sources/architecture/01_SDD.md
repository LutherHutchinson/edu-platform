# SDD — архитектура платформы
Статус: проект v0.1 для согласования. Основание: Техническое задание и брифы разработчика и дизайнера, редакции Django. Все новые идентификаторы, схемы, сроки и технические контракты ниже — проектные решения, а не утверждённые нормы. При конфликте действует согласованное ТЗ.

## 1. Контекст и границы
React/TypeScript (FSD), Django 5.2 LTS/Python 3.13 (проверить совместимость), DRF, PostgreSQL, Psycopg 3, Celery/Redis, S3/MinIO, Monaco, Nginx/Gunicorn. Модульный монолит. MVP не зависит от LMS. Django Admin только для служебных операций.
```mermaid
flowchart TD
  B[Browser React] --> N[Nginx HTTPS]
  N --> D[Django DRF]
  D --> P[(Platform PostgreSQL)]
  D --> O[(S3 private)]
  D --> Q[Redis broker]
  Q --> W[Celery orchestration]
  W --> M[Database Manager]
  W --> R[Isolated runners]
  M --> S[(Student PostgreSQL pool)]
  R --> S
  W --> O
  W --> A[AI provider / SMTP]
```
## 2. Модули и владение
| Django app | Ответственность |
|---|---|
| identity | User, Session, RoleGrant, TOTP |
| courses | CourseRun, Stream, Group, Enrollment, Invitation, LessonAccess |
| assignments | ContentVersion, Assignment, Attempt, LessonProgress |
| projects | Topic, Project, Checkpoint, TransferPlan |
| database_manager | Workspace, provisioning, restore, leases |
| sql_execution | Script, Execution, runner gateway |
| assessment | Submission, Review, GradeRevision, Remark, CompetencyEvidence, ExamAttempt |
| knowledge | Article, Bookmark, Note |
| ai_assistant | AIRequest, quota, retrieval |
| analytics | read models, rating, aggregate reports |
| notifications | Announcement, Notification, delivery |
| audit | AuditEvent, OutboxEvent |

## 3. Структура репозитория
```
backend/config/{settings,urls,celery}.py
backend/apps/<module>/{domain,application,adapters,infrastructure}/
backend/apps/<module>/{models.py,apps.py,migrations/}
frontend/src/{app,pages,widgets,features,entities,shared}/
runners/{sql,python}/
contracts/openapi.yaml
infra/{compose,nginx,deploy}/
tests/{unit,integration,e2e,security,load}/
```
models.py импортирует ORM-модели адаптера для регистрации Django; домен не импортирует Django. Use case зависит от портов; DRF serializer валидирует форму, use case — инварианты. Межмодульные вызовы через публичные application services, не через чужие таблицы на запись. FSD: зависимости только вниз, публичные API слайсов; shared не знает бизнес-сущностей.
## 4. Транзакции и фоновые операции
Основная БД: transaction.atomic, блокировка select_for_update при конкуренции за тему, сдаче и квоте. Уникальные ограничения — последняя линия защиты. Внешние операции не держат транзакцию открытой. Outbox в той же транзакции; диспетчер публикует событие, потребитель дедуплицирует по event_id. Celery at-least-once; повтор безопасен, состояние операции хранится в PostgreSQL, не только Redis. Очереди provision, execution, assessment, backup, ai, notification; отдельные worker pools. Beat — один активный экземпляр. Повторы с backoff только для временных сбоев, конечная ошибка и ручной повтор с аудитом. Lease с fencing token предотвращает конкурирующие операции над workspace.
## 5. Жизненный цикл учебной БД
Workspace: PROVISIONING → READY → BUSY/RESTORING → READY; ERROR/ARCHIVED. Database Manager создаёт случайное имя БД и роль с минимальными правами; отдельный provisioning credential. Студент не получает постоянный пароль или прямой сетевой доступ. Запрет CONNECT к чужим БД, запрет superuser/CREATEROLE/CREATEDB, опасных расширений и файловых функций. Для практик с административными правами — отдельный уничтожаемый экземпляр. Сессии привязаны к workspace и пользователю; для транзакционных упражнений выделенная сессия с TTL и принудительным rollback при истечении. Лимиты statement_timeout, lock_timeout, idle_in_transaction_session_timeout, соединений, объёма данных и результата. Общий PostgreSQL не гарантирует жёсткую изоляцию CPU/памяти; опасные задания выносить в отдельные экземпляры с cgroups. Python runner без root, read-only rootfs, временный диск, seccomp, без Docker socket, ограничение PID/CPU/RAM/времени, egress только к назначенной БД через контролируемый канал. Не считать Docker единственной границей безопасности; провести threat model и тест побега.
## 6. Сдача и восстановление
При submit: авторизация, проверка дедлайна и версии, блокировка записи workspace, завершение/отмена активных транзакций, согласованный dump и манифест файлов с хешами, публикация immutable Submission только после проверки целостности. При сбое — состояние FAILED, безопасный повтор той же операции без расходования официальной попытки. Автотесты и преподаватель работают в отдельной копии. Оценка и замечания — отдельные сущности; исправление не меняет GradeRevision. Коррекция ошибочной оценки — новая ревизия с причиной. Откат: checkpoint текущего состояния, restore в новую БД, проверка, атомарное переключение указателя workspace, очистка старой после подтверждения. При сбое старая БД остаётся активной. TransferPlan привязан к версиям обеих сред, проверяет зависимости, конфликт и подтверждение; при изменении версии требуется новый preview.
## 7. Проверка и ИИ
Автотесты сравнивают поведение, структуру, типы и мультимножества строк; порядок только если требуется заданием; тестовые данные и критерии скрыты. Технический сбой не равен неверному ответу. Экспертные критерии — очередь Review. Компетенции рассчитываются по версионированным картам доказательств, не по активности. Рейтинг — только подтверждённые баллы. AIRequest: резерв квоты атомарно, вызов провайдера вне транзакции, списание при успешном ответе, возврат при техническом сбое. 10/сутки по времени платформы; уровни 1–5 последовательно, ограничение экзамена на сервере также для свободных вопросов. RAG только по разрешённым версиям материалов, минимизация передаваемых данных, SQL/контент считать недоверенным вводом. ИИ не оценивает защиту и не исполняет изменения самостоятельно.
## 8. Безопасность и эксплуатация
Same-origin SPA/API, Secure HttpOnly session cookie, CSRF token и Origin для изменяющих запросов, Argon2id, TOTP staff, rate limits, отзыв сессий. RBAC scope проверяется в queryset и use case; deny by default. S3 private, короткоживущие ссылки после проверки прав; аудит скачивания чувствительных файлов. Секреты вне git, TLS, отдельные сетевые сегменты, редактирование логов для исключения паролей/токенов. CI: lint, typecheck, unit, PostgreSQL integration, OpenAPI diff, dependency scan, image scan, staging smoke. Миграции expand/contract, резервирование перед опасной миграцией, rollback приложения без потери данных. Метрики latency, error rate, queue lag, runner saturation, disk, backup age; correlation_id в логах.
## 9. Предлагаемые эксплуатационные цели
1000 студентов, 50 преподавателей, 30 групп, пик 200, запас 500; 50 SQL-сессий/20 Python-запусков. 99,5% доступности, RPO 1 ч, RTO 4 ч — проверить на всех типах данных, включая файлы и учебные БД; ежедневный dump сам по себе RPO 1 ч не обеспечивает. WAL/PITR, отдельные копии S3, шифрование вне основного сервера; 35 дней daily/12 месяцев monthly — рекомендация. Ежеквартальный restore drill. Прокторинг выключен по умолчанию, правовые основания и сроки хранения утверждает университет. Открытые решения: бюджет, инфраструктура, политика хранения, веса/пороги, AI-провайдер, точные квоты и SLO.
