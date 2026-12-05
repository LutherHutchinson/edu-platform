# WORK-M0-009, срез 3: identity

## RED
Дата: 2026-12-05. PostgreSQL 18 из `deploy/compose.yaml`. Заглушки: модели и миграция таблиц без прав `edu_app`, команды и `get_actor` с сигнатурами контракта и `NotImplementedError`, страниц нет.

```
uv run pytest -q  (UV_ENV_FILE=.env)
exit 1: 85 failed, 133 passed
```

Все падения в `tests/modules/identity/`: команды не реализованы (`NotImplementedError`), страницы отвечают 404, команды `bootstrap_admin` нет. Тесты срезов 1 и 2 и сверка контрактов прошли. Из тестов identity сразу прошёл только `test_threads_use_separate_connections`: он проверяет саму обвязку конкурентных тестов.

Первый запуск не засчитан: база была остановлена, 146 ошибок соединения.

## Список падений
```
tests/modules/identity/test_identity.py::test_registration_creates_account_without_roles
tests/modules/identity/test_identity.py::test_taken_email_gets_the_same_answer
tests/modules/identity/test_identity.py::test_registration_validates_input[not-an-email-korova-na-lugu-42-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[address1-korova-na-lugu-42-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-short1-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-12345678901-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-password123-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-password5-\u0418\u043c\u044f]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-korova-na-lugu-42-
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-korova-na-lugu-42-name7]
tests/modules/identity/test_identity.py::test_registration_validates_input[user@example.test-korova-na-lugu-42-a\x00b]
tests/modules/identity/test_identity.py::test_student_logs_in_without_totp
tests/modules/identity/test_identity.py::test_wrong_credentials[True-ne-tot-parol-1]
tests/modules/identity/test_identity.py::test_wrong_credentials[False-korova-na-lugu-42]
tests/modules/identity/test_identity.py::test_staff_needs_valid_totp[]
tests/modules/identity/test_identity.py::test_staff_needs_valid_totp[000000]
tests/modules/identity/test_identity.py::test_staff_needs_valid_totp[abcdef]
tests/modules/identity/test_identity.py::test_staff_without_device_cannot_log_in
tests/modules/identity/test_identity.py::test_staff_without_mfa_cannot_manage_roles[assign_role]
tests/modules/identity/test_identity.py::test_staff_without_mfa_cannot_manage_roles[revoke_role]
tests/modules/identity/test_identity.py::test_only_admin_manages_roles[None-assign_role]
tests/modules/identity/test_identity.py::test_only_admin_manages_roles[None-revoke_role]
tests/modules/identity/test_identity.py::test_only_admin_manages_roles[teacher-assign_role]
tests/modules/identity/test_identity.py::test_only_admin_manages_roles[teacher-revoke_role]
tests/modules/identity/test_identity.py::test_guest_cannot_manage_roles[assign_role]
tests/modules/identity/test_identity.py::test_guest_cannot_manage_roles[revoke_role]
tests/modules/identity/test_identity.py::test_assign_and_revoke_role
tests/modules/identity/test_identity.py::test_role_input_is_validated[student-None]
tests/modules/identity/test_identity.py::test_role_input_is_validated[-None]
tests/modules/identity/test_identity.py::test_role_input_is_validated[teacher-scope2]
tests/modules/identity/test_identity.py::test_role_input_is_validated[teacher-scope3]
tests/modules/identity/test_identity.py::test_role_for_unknown_user
tests/modules/identity/test_identity.py::test_revoked_role_stops_working_in_open_session
tests/modules/identity/test_identity.py::test_new_role_does_not_give_mfa_to_open_session
tests/modules/identity/test_identity.py::test_old_session_is_rejected[change0]
tests/modules/identity/test_identity.py::test_old_session_is_rejected[change1]
tests/modules/identity/test_identity.py::test_blocked_user_cannot_log_in
tests/modules/identity/test_identity.py::test_unknown_session_is_rejected[session0]
tests/modules/identity/test_identity.py::test_unknown_session_is_rejected[session1]
tests/modules/identity/test_identity.py::test_unknown_session_is_rejected[session2]
tests/modules/identity/test_identity.py::test_bootstrap_admin_only_while_there_is_none
tests/modules/identity/test_identity.py::test_bootstrap_admin_needs_registered_user
tests/modules/identity/test_identity.py::test_totp_step_is_accepted_once
tests/modules/identity/test_identity.py::test_confirming_code_cannot_be_reused_for_login
tests/modules/identity/test_identity.py::test_confirmed_device_cannot_be_replaced_by_password
tests/modules/identity/test_identity.py::test_unconfirmed_device_is_replaced
tests/modules/identity/test_identity.py::test_enroll_needs_staff_and_password[False-korova-na-lugu-42]
tests/modules/identity/test_identity.py::test_enroll_needs_staff_and_password[True-ne-tot-parol-1]
tests/modules/identity/test_identity.py::test_confirm_without_enrollment
tests/modules/identity/test_identity.py::test_stored_password_and_secret_are_protected
tests/modules/identity/test_identity.py::test_login_failures_are_limited
tests/modules/identity/test_identity.py::test_successful_logins_do_not_use_the_limit
tests/modules/identity/test_identity.py::test_limit_expires_with_the_window
tests/modules/identity/test_identity.py::test_registrations_are_limited_per_address
tests/modules/identity/test_identity_web.py::test_registration_ignores_role_fields
tests/modules/identity/test_identity_web.py::test_registration_page_hides_taken_email
tests/modules/identity/test_identity_web.py::test_staff_journey_under_app_role
tests/modules/identity/test_identity_web.py::test_old_web_session_is_anonymous[change0]
tests/modules/identity/test_identity_web.py::test_old_web_session_is_anonymous[change1]
tests/modules/identity/test_identity_web.py::test_errors_have_contract_status[/register-data0-422]
tests/modules/identity/test_identity_web.py::test_errors_have_contract_status[/register-data1-422]
tests/modules/identity/test_identity_web.py::test_errors_have_contract_status[/login-data2-401]
tests/modules/identity/test_identity_web.py::test_errors_have_contract_status[/totp-data3-401]
tests/modules/identity/test_identity_web.py::test_limited_login_page
tests/modules/identity/test_identity_web.py::test_post_without_csrf_token_is_rejected[/register]
tests/modules/identity/test_identity_web.py::test_post_without_csrf_token_is_rejected[/login]
tests/modules/identity/test_identity_web.py::test_post_without_csrf_token_is_rejected[/logout]
tests/modules/identity/test_identity_web.py::test_post_without_csrf_token_is_rejected[/totp]
tests/modules/identity/test_identity_web.py::test_post_without_csrf_token_is_rejected[/totp/confirm]
tests/modules/identity/test_identity_web.py::test_post_with_csrf_token_is_accepted
tests/modules/identity/test_identity_web.py::test_logout_requires_post
tests/modules/identity/test_identity_races.py::test_one_code_logs_in_once[0]
tests/modules/identity/test_identity_races.py::test_one_code_logs_in_once[1]
tests/modules/identity/test_identity_races.py::test_one_code_logs_in_once[2]
tests/modules/identity/test_identity_races.py::test_concurrent_assignments_create_one_role[0]
tests/modules/identity/test_identity_races.py::test_concurrent_assignments_create_one_role[1]
tests/modules/identity/test_identity_races.py::test_concurrent_assignments_create_one_role[2]
tests/modules/identity/test_identity_races.py::test_concurrent_registrations_create_one_user[0]
tests/modules/identity/test_identity_races.py::test_concurrent_registrations_create_one_user[1]
tests/modules/identity/test_identity_races.py::test_concurrent_registrations_create_one_user[2]
tests/modules/identity/test_identity_races.py::test_last_login_attempt_is_not_shared[0]
tests/modules/identity/test_identity_races.py::test_last_login_attempt_is_not_shared[1]
tests/modules/identity/test_identity_races.py::test_last_login_attempt_is_not_shared[2]
tests/modules/identity/test_identity_races.py::test_last_registration_attempt_is_not_shared
tests/modules/identity/test_identity_races.py::test_concurrent_bootstrap_gives_one_admin
```

## GREEN
Дата: 2026-12-05, commit `df3a73c`.

| Команда | Exit | Результат |
|---|---|---|
| `uv run pytest -q` с `UV_ENV_FILE=.env` | 0 | 219 passed |
| `tests/modules/identity/test_identity_races.py`, 5 прогонов отдельно | 0 | 15 passed в каждом |
| `uv run ruff check .`, `ruff format --check .` | 0 | без замечаний |
| `uv run python tools/check_arch.py`, `tools/check_docs.py` | 0 | ok |
| `manage.py makemigrations --check --dry-run` | 0 | `No changes detected` |
| `migrate identity 0001`, затем `migrate` на рабочей БД | 0 | права откатываются и выдаются |

## Найдено и исправлено во время GREEN
| Находка | RED | Исправление |
|---|---|---|
| `register` считал любое нарушение целостности занятым email, в том числе сбой записи аудита | `test_audit_failure_is_not_reported_as_taken_email` падал | молчание только если email действительно занят |
| страница с секретом TOTP могла кешироваться | проверка `no-store` в сквозном тесте падала | `never_cache` |
| тесты с фикстурой `committed`, запущенные без тестов с `django_db`, работали на рабочей БД: pytest-django не создавал тестовую. Фикстура появилась в срезе audit | отдельный запуск файла конкурентных тестов: 14 failed, `relation "identity_loginthrottle" does not exist` | тестовая БД создаётся всегда, перед очисткой проверяется префикс `test_` |

По последней находке: очистка выполнялась на рабочей БД разработчика. Проверено после запусков: в `audit_auditevent` 0 строк, последовательность не использовалась, то есть записей там не было; триггеры включены.

REFACTOR: отдельных изменений после GREEN нет.

## Чистый клон, повтор F-ENV-01
Новая папка и том, команды из `environment.md`. Миграции audit и identity применены, 219 passed. Сквозной сценарий настоящими HTTP-запросами к `runserver` под `edu_app`: регистрация 200, `bootstrap_admin`, привязка и подтверждение TOTP 200, вход 302, выход 302. Пароля и секрета TOTP в логе `runserver` нет; лог PostgreSQL тогда не проверялся, см. [ревью](review.md). В аудите: `user.registered`, `role.bootstrapped`, `totp.enrolled`, `totp.confirmed`, `user.authenticated`.

## Принято с планом среза
- `client_addr` добавлен в `ActorContext` и `contracts/README.md`: разрешение владельца, путь вне списка паспорта
- Правила пароля: стандартные проверки Django, минимум 8 символов; максимум 128
- Посторонний может на окно закрыть вход по чужому email; окно фиксированное, на границе проходит до удвоенного числа попыток
- Команды блокировки пользователя нет, F-IAM-08 проверен прямым изменением в БД

## Ограничения
- До подтверждения устройства знающий пароль сотрудника может привязать своё: следует из дополнения паспорта
- Отозвать можно и последнюю роль admin, после чего `bootstrap_admin` снова доступен
- Старые окна `LoginThrottle` не удаляются
- Восстановление доступа без устройства TOTP не решено (открытый вопрос паспорта)

## Не проверено
- CI на GitHub не запускался, нужен push с разрешения владельца
- Независимое ревью (G2-04) не проводилось, статусы G2 не менялись
- Страницы не проверялись глазами в браузере
