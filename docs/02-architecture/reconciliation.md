# Начальная сверка

| Позиция | Ранний источник | Позднее решение | Статус |
|---|---|---|---|
| Модули | architecture/01_SDD.md: 12 приложений, включая database_manager и sql_execution | 20 приложений, environments и execution | Позднее решение приоритетно; проверить остальные ссылки |
| Frontend | Ранняя схема Browser React | Django Application Shell, HTMX/Alpine и React для сложных областей | Уточнить схемы |
| Владение Submission | Ранний SDD: assessment | assignments | Уточнить FK и контракты |
| Enrollment | Ранние обсуждения academic_structure | courses; GroupMembership остаётся academic_structure | Уточнить зависимости |
| Лимиты | Разные предварительные значения | Единый Resource Limit Registry после PoC | Открыто |

Не является полным реестром из 20 позиций. Не присваивать окончательные ADR ID до сверки истории.

## Дополнение 0.9.3
Прежние PostgreSQL-only ограничения учебных сред заменены PostgreSQL-first, not PostgreSQL-only. Платформенная БД и проект первой дисциплины остаются PostgreSQL. Education Model First разрешает приоритет продуктовых требований, но не закрывает методическое согласование РПД.
