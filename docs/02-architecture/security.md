# Security Architecture

Default deny, RBAC+Scope+ReBAC+ABAC+Capability. Серверная объектная авторизация, 404 для скрытого ресурса, 403 для видимого запрещённого. Сессии HttpOnly Secure CSRF, Argon2id, MFA персонала. Технические роли не дают академических полномочий. Краткоживущие capability с audience, generation, fencing, expiry. Отдельные учебные БД и роли, изоляция runner, deny network по умолчанию, ограничения ресурсов. SQLite вне Django, запрет расширений, ограничение ATTACH/PRAGMA, карантин. gVisor кандидат, не доказанная граница. Скрытые тесты вне недоверенного процесса. Аудит без секретов.

Статус: Draft; детализация и техническая проверка предстоят.
