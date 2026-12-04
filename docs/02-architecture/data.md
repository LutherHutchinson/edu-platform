# Data Architecture

BigAutoField внутренний, UUIDv4 публичный, UTC, Decimal, SHA-256, контролируемый JSONB. Нет универсального soft delete. Submission неизменяемая, GradeRevision append-only. Контент и политики версионируются; проект и среда имеют стабильные ID. Снимки не содержат RAM kernel. SQLite — учебный файл, не замена PostgreSQL ядра. Физические таблицы и FK требуют отдельной спецификации.

Статус: Draft; детализация и техническая проверка предстоят.
