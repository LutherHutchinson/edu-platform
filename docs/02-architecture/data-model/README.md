# Модель данных M1a

Статус: принята владельцем 2026-12-04 (WORK-M0-003). Это логическая модель: моделей Django и миграций нет, типы проверяются на реальном PostgreSQL до G2.

## Документы
- [access-and-course.md](access-and-course.md) — identity, academic_structure, courses, knowledge
- [assignments-and-grades.md](assignments-and-grades.md) — assignments, assessment
- [runtime-and-files.md](runtime-and-files.md) — environments, execution, storage, operations, audit
- [../foreign-keys.yaml](../foreign-keys.yaml) — связи между модулями

## Общие правила
В таблицах сущностей эти поля не повторяются.

- `id` BigAutoField внутренний, `uuid` UUIDv4 публичный и уникальный
- `created_at` UTC; у изменяемых записей ещё `updated_at` и `version` для OCC
- Баллы и проценты в Decimal
- Универсального soft delete нет: прекращение действия выражается статусом или датой окончания
- Неизменяемые записи не обновляются и не удаляются; для критичных таблиц это дополнительно защищается правами и триггером PostgreSQL

## Связи между модулями
- По направлению разрешённой синхронной зависимости ставится FK с `on_delete=PROTECT`, объявленный строкой `app.Model` без импорта модели
- Против направления хранится только `*_uuid` без FK, существование проверяет вызывающий workflow
- Обход чужих моделей через ORM запрещён, данные берутся через публичные запросы модуля

Почему так: академические записи не должны ссылаться в пустоту, а границы модулей держатся на запрете импортов и ORM-обхода.
