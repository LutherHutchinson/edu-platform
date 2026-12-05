# WORK-M0-009, срез 4: копия и восстановление

## RED
Дата: 2026-12-05. PostgreSQL 18 из `deploy/compose.yaml`. Заглушка `tools/db_backup.py`: разбирает аргументы и завершается с кодом 0.

```
uv run pytest -q  (UV_ENV_FILE=.env)
exit 1: 24 failed, 219 passed
```

Все падения в `tests/foundation/test_backup.py`: копия не создаётся, отказов нет. Тесты срезов 1–3 прошли.

## Список падений
```
tests/foundation/test_backup.py::test_backup_is_private_and_not_overwritten
tests/foundation/test_backup.py::test_failed_backup_leaves_no_files
tests/foundation/test_backup.py::test_restore_into_new_database_keeps_data
tests/foundation/test_backup.py::test_restore_into_existing_empty_database
tests/foundation/test_backup.py::test_restored_history_is_protected_from_app[UPDATE audit_auditevent SET reason = 'forged']
tests/foundation/test_backup.py::test_restored_history_is_protected_from_app[DELETE FROM audit_auditevent]
tests/foundation/test_backup.py::test_restored_history_is_protected_from_app[TRUNCATE audit_auditevent]
tests/foundation/test_backup.py::test_restored_history_is_protected_from_app[ALTER TABLE audit_auditevent DISABLE TRIGGER ALL]
tests/foundation/test_backup.py::test_restored_triggers_and_grants
tests/foundation/test_backup.py::test_damaged_backup_is_rejected_before_the_database[truncate]
tests/foundation/test_backup.py::test_damaged_backup_is_rejected_before_the_database[flip_byte]
tests/foundation/test_backup.py::test_damaged_backup_is_rejected_before_the_database[drop_checksum]
tests/foundation/test_backup.py::test_failed_restore_leaves_target_empty[garbage]
tests/foundation/test_backup.py::test_failed_restore_leaves_target_empty[truncate]
tests/foundation/test_backup.py::test_restore_error_does_not_print_data
tests/foundation/test_backup.py::test_non_empty_target_is_refused[CREATE TABLE keep (x int); INSERT INTO keep VALUES (1)]
tests/foundation/test_backup.py::test_non_empty_target_is_refused[CREATE SCHEMA other]
tests/foundation/test_backup.py::test_non_empty_target_is_refused[CREATE FUNCTION keep() RETURNS int LANGUAGE sql AS 'SELECT 1']
tests/foundation/test_backup.py::test_non_empty_target_is_refused[CREATE TYPE mood AS ENUM ('ok')]
tests/foundation/test_backup.py::test_working_database_is_refused
tests/foundation/test_backup.py::test_target_name_is_validated[Bad-Name]
tests/foundation/test_backup.py::test_target_name_is_validated[x; DROP DATABASE edu]
tests/foundation/test_backup.py::test_target_name_is_validated[-h]
tests/foundation/test_backup.py::test_target_name_is_validated[aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]
```
