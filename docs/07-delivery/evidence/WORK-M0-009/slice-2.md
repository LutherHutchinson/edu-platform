# WORK-M0-009, срез 2: audit

## RED
Дата: 2026-12-05. Окружение готово: роль `edu_app` создана `deploy/initdb/10-app-role.sh`, повторный запуск проходит; до тестов audit набор среза 1 с двумя ролями был зелёным (67 passed). Заглушки: модель и миграция таблицы без прав и триггера, `record` ничего не пишет, `events_for` возвращает пустой список.

```
uv run pytest -q  (UV_ENV_FILE=.env)
exit 1: 57 failed, 71 passed
```

| Сценарий | Причина падения |
|---|---|
| F-AUD-01, 05 | событие не создаётся |
| F-AUD-02 | нет отказа вне транзакции, при неверном событии и сбое записи изменение фиксируется |
| F-AUD-03, неверный ввод | `ValidationError` не возникает |
| F-AUD-04 | у `edu_app` нет даже SELECT, триггера нет: владелец с правами меняет историю |
| F-AUD-06 | `Forbidden` не возникает |

Прошли сразу: сигнатуры и неизменяемость DTO (заглушки уже повторяют контракт), отсутствие привилегий у роли.

## Список падений
```
tests/modules/audit/test_audit.py::test_service_command_has_no_author
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data0]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data1]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data2]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data3]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data4]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data5]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data6]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data7]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data8]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data9]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data10]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data11]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data12]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data13]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data14]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data15]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data16]
tests/modules/audit/test_audit.py::test_secrets_are_rejected[data17]
tests/modules/audit/test_audit.py::test_harmless_keys_are_accepted
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields0]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields1]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields2]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields3]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields4]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields5]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields6]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields7]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields8]
tests/modules/audit/test_audit.py::test_invalid_input_is_rejected[fields9]
tests/modules/audit/test_audit.py::test_invalid_object_is_rejected[obj0]
tests/modules/audit/test_audit.py::test_invalid_object_is_rejected[obj1]
tests/modules/audit/test_audit.py::test_invalid_object_is_rejected[obj2]
tests/modules/audit/test_audit.py::test_app_role_can_append
tests/modules/audit/test_audit.py::test_events_of_requested_object_only
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor0-user]
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor1-user]
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor2-user]
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor3-user]
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor4-user]
tests/modules/audit/test_audit.py::test_foreign_events_are_forbidden[actor5-course]
tests/modules/audit/test_audit.py::test_own_account_events_are_visible
tests/modules/audit/test_audit.py::test_event_is_written_with_the_change
tests/modules/audit/test_audit.py::test_invalid_event_rolls_back_the_change
tests/modules/audit/test_audit.py::test_database_failure_of_audit_rolls_back_the_change
tests/modules/audit/test_audit.py::test_record_requires_a_transaction
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[UPDATE
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[DELETE
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[TRUNCATE
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[ALTER
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[DROP
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[DROP
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[SET
tests/modules/audit/test_audit.py::test_app_role_cannot_change_history[SET
tests/modules/audit/test_audit.py::test_trigger_holds_even_with_privileges[UPDATE
tests/modules/audit/test_audit.py::test_trigger_holds_even_with_privileges[DELETE
tests/modules/audit/test_audit.py::test_trigger_holds_even_with_privileges[TRUNCATE
```
