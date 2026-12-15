# Контракты M1a

Статус: приняты владельцем 2026-12-04 (WORK-M0-004). Это проект интерфейсов, кода нет.

## Документы
- [access-and-course.md](access-and-course.md) — identity, academic_structure, courses, knowledge
- [assignments-and-grades.md](assignments-and-grades.md) — assignments, assessment
- [runtime-and-files.md](runtime-and-files.md) — environments, execution, storage, operations, audit
- [workflows.md](workflows.md) — межмодульные процессы и веб-запросы SQL
- [runner.md](runner.md) — протокол runner
- [sqlite-adapter.md](sqlite-adapter.md) — адаптер SQLite (проект по пробе WORK-M1B-001)
- [events.md](events.md) — события

## Публичная поверхность модуля
Модуль открывает `contracts` (DTO), `commands`, `queries`, `exceptions`. Всё остальное внутреннее. DTO неизменяемые (`dataclass(frozen=True)`), ссылаются на объекты по UUID и не содержат ORM-моделей.

## ActorContext
Строится сервером из сессии, из тела запроса не принимается: user_uuid, роли с областями, session_epoch, mfa_passed, correlation_id, client_addr (адрес из запроса для лимитов, у служебных команд пуст). Каждая команда и запрос получают его первым аргументом и сами проверяют права на объект. Фоновые задачи получают ActorContext сервисной роли с исходным автором и перепроверяют полномочия перед изменением.

## Проверки, вынесенные в workflow
Часть модулей по зависимостям не знает область преподавателя. Эти команды не имеют прямого веб-доступа, область проверяет workflow: identity.issue_password_reset, academic_structure.transfer_history, environments.get для преподавателя, audit.events_for.

## Общие ошибки
| Код | HTTP | Когда |
|---|---|---|
| unauthenticated | 401 | нет действующей сессии |
| forbidden | 403 | объект виден, действие запрещено |
| not_found | 404 | объекта нет или он скрыт |
| validation | 422 | неверные данные |
| conflict | 409 | недопустимое состояние |
| version_conflict | 409 | expected_version устарела |
| idempotency_mismatch | 409 | тот же ключ с другим содержимым |
| rate_limited | 429 | лимит частоты или параллельности |
| unavailable | 503 | инфраструктурный сбой, повтор допустим |

В таблицах команд общие ошибки доступа не повторяются.

## Мутации
- Изменяемые объекты принимают expected_version
- Длительные и повторяемые операции принимают idempotency_key, уникальный для actor и вида операции
- Команда атомарна внутри платформенной БД; внешние вызовы не выполняются внутри транзакции
- Критичные действия пишут AuditEvent в той же транзакции
