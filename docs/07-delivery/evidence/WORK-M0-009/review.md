# WORK-M0-009 — независимое ревью

Дата: 2026-12-05. Отдельный агент по запросу владельца, репозиторий только читал. Диапазон `17cca3c..f8b5ebf`. Сам запустил: 243 passed, ruff, check_arch, check_docs без замечаний; пробы на временных базах.

Вердикт первого ревью: одна блокирующая находка. Исправлена и закрыта повторным ревью, см. ниже.

## Блокирующая
**B1. Повторная регистрация пишет в лог PostgreSQL email, ФИО и хеш argon2id** (`src/modules/identity/commands.py`, `register`). `INSERT` занятого email падает на unique, сервер пишет `STATEMENT` со значениями и `DETAIL` с email. Это штатный путь AC-001-07, доступный гостю. Открытого пароля в логе нет.

Подтверждено автором: в логе контейнера БД 70 ошибок уникальности по `identity_user` и 70 строк с хешем (синтетические данные тестов).

Гипотеза того же класса: конфликт параллельного `enroll_totp` запишет шифртекст секрета TOTP.

## Неблокирующие
| ID | Находка | Проверка ревьюером |
|---|---|---|
| N1 | `edu_app` может вставить событие с произвольными `id`, `created_at`, `occurred_at`: подделка прошлого и отказ следующих записей из-за занятого `id`. Существующие строки не меняются | воспроизведено |
| N2 | роль `admin` с областью даёт глобальные права: проверки не смотрят на scope | воспроизведено |
| N3 | проверка пустоты цели не видит `ALTER DEFAULT PRIVILEGES` и large objects; восстановление выдало `edu_app` лишние права на аудит. Предусловие создаёт только владелец БД, но F-BKP-04 нарушен | воспроизведено |
| N4 | F-ARC-02 обходится реэкспортом: `from modules.identity.queries import User` | вызов проверки |
| N5 | `bootstrap_admin` не проверяет actor; email не подтверждается, посторонний может заранее занять адрес будущего admin | по коду |
| N6 | вход ограничен только по email: перебор пароля по разным email не ограничен | по коду |
| N7 | две копии в один путь: проигравшая может удалить файлы первой | гипотеза |
| N8 | фильтр ключей аудита пропускает `sessionid`, `passphrase`, `pass`, `jwt`, `recovery_code`, кириллицу; сейчас таких ключей никто не передаёт | воспроизведено |
| N9 | не настроен `LOGGING` для WSGI; сессия сотрудника 2 недели без idle-таймаута; `data` неизменяем только на верхнем уровне; `restore` принимает пустые `postgres` и `template1` | по коду |

## Пробелы в тестах
- нет отказа входа с кодом неподтверждённого устройства и с кодом за пределами окна
- расход лимита в `confirm_totp` не проверен
- откат при сбое аудита проверен только для `register`; остальные команды identity тестируются внутри общей транзакции
- нет гонок `confirm` против `enroll`, параллельных `enroll`, `confirm`, `revoke_role`
- отзыв роли проверен на `assign_role`, но не на `events_for`
- `assign_role` и `revoke_role` не проверены под `edu_app`
- после восстановления проверены не все запреты F-AUD-04
- «не в логе» проверяется только по логу приложения, лог PostgreSQL не проверялся
- нет негативных случаев для N2, N3, N4

## Что ревьюер не проверял
CI на GitHub, `.env.example`, чистый клон и новый том, перенос копии в новый кластер, страницы в браузере, мутации тестов, принудительную гонку N7.

## Исправление B1 и N1–N4
По решению владельца 2026-12-05.

### RED
```
uv run pytest -q  (UV_ENV_FILE=.env), код до исправлений
exit 1: 21 failed, 265 passed
```

```
tests/modules/identity/test_identity_review.py::test_taken_email_causes_no_database_error
tests/modules/identity/test_identity_review.py::test_admin_role_cannot_be_scoped
tests/modules/identity/test_identity_review.py::test_scoped_admin_row_gives_no_rights
tests/foundation/test_backup.py::test_non_empty_target_is_refused[ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO edu_app]
tests/foundation/test_backup.py::test_non_empty_target_is_refused[SELECT lo_create(0)]
tests/foundation/test_backup.py::test_restore_reports_weakened_audit_protection
tests/modules/audit/test_audit.py::test_app_role_cannot_choose_id_or_time[-1000]
tests/modules/audit/test_audit.py::test_app_role_cannot_choose_id_or_time[1]
tests/modules/audit/test_audit.py::test_app_role_cannot_choose_id_or_time[2]
tests/modules/audit/test_audit.py::test_app_role_cannot_choose_id_or_time[3]
tests/modules/identity/test_identity_review.py::test_concurrently_taken_email_causes_no_database_error
tests/modules/identity/test_identity_review.py::test_concurrent_enrollment_causes_no_database_error
tests/modules/identity/test_identity_review.py::test_server_log_does_not_quote_failed_statements
tests/modules/identity/test_identity_review.py::test_audit_failure_rolls_back_the_change[prepare_enroll]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[from modules.audit.queries import AuditEvent-AuditEvent]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[from modules.audit.queries import models-models]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[from modules.audit import queries\nqueries.AuditEvent.objects.all()-AuditEvent]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[from modules.audit import queries as q\nq.AuditEvent-AuditEvent]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[import modules.audit.queries\nmodules.audit.queries.AuditEvent-AuditEvent]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[import modules.audit.queries as q\nq.AuditEvent-AuditEvent]
tests/tools/test_check_arch.py::test_reexport_through_public_part_is_internal[from modules.audit.queries import *-*]
```

`test_audit_failure_rolls_back_the_change[prepare_enroll]` нашёл ещё один дефект: сбой записи аудита в `enroll_totp` выдавался за `conflict`. Гипотеза ревьюера о конфликте параллельной привязки подтвердилась: вставка падала с ошибкой БД. Остальные новые тесты на пробелы покрытия прошли сразу.

### GREEN
Commit `6e78986`.

| ID | Исправление |
|---|---|
| B1 | `register` и `enroll_totp` вставляют строки через `ON CONFLICT DO NOTHING`; в Compose `log_min_error_statement=panic` и `log_error_verbosity=terse` |
| N1 | миграция `audit 0003`: `id` и время события выставляет триггер на сервере |
| N2 | `admin` с областью не назначается; права дают только `admin` без области |
| N3 | непустой считается и цель с default privileges или large objects; после восстановления проверяются права `edu_app` и триггеры аудита |
| N4 | из чужой публичной части доступны только её собственные имена, а также взятые из `shared` и своих `contracts`, `exceptions` |

| Команда | Результат |
|---|---|
| `uv run pytest -q` | exit 0, 286 passed |
| `ruff check`, `ruff format --check`, `check_arch`, `check_docs`, `makemigrations --check` | exit 0 |
| `migrate audit 0002`, затем `migrate` на рабочей БД | exit 0 |
| лог PostgreSQL после полного прогона | 0 строк с `argon2id`, 0 строк `STATEMENT` и `DETAIL` |
| временный контейнер с новым томом, скриптом роли и новыми параметрами запуска | роль `edu_app` создана |

REFACTOR: отдельных изменений после GREEN нет.

## Повторное ревью по B1
Тот же агент, HEAD `6e78986`, 286 passed. **B1 закрыта, новых блокирующих находок и блокирующих регрессий от N1–N4 нет.** Пробы под `edu_app`: 105 одновременных и повторных `register`, гонки `enroll_totp` и `confirm_totp`; в логе PostgreSQL нет маркера ФИО, email, хешей и шифртекста, ошибок уникальности по пользователям и устройствам нет.

Не проверял: CI на GitHub, чистый клон, HTTP-путь отдельно, `.env.example`, RED повторно, N5–N9.

## Открытые неблокирующие
Ждут решения владельца.
- при одновременной первой привязке TOTP успешны оба вызова, секрет одного становится недействительным
- копия, снятая до миграции `audit 0003`, восстановится, но инструмент сообщит о неполной защите
- `check_arch` обходится присваиванием (`User = models.User` в публичной части, `c = commands; c.models`); имя, объявленное внутри `if` или `try`, даёт ложное срабатывание
- вне Compose настройки лога PostgreSQL нужно задавать отдельно

## Пробелы в тестах после исправлений
Перечисленные первым ревью покрыты тестами в `f4ac7b5`.

## Исправление N5–N9
План одобрен владельцем. Независимого ревью этих изменений не было.

RED, commit `c462f02`: 28 падений в новых тестах, по ожидаемым причинам.

| ID | Исправление | Commit |
|---|---|---|
| N5 | `bootstrap_admin` показывает ФИО и дату регистрации и ждёт подтверждения, `--yes` без терминала | `390af09` |
| N6 | 100 неудачных входов с адреса за окно (`LOGIN_ADDR_LIMIT`), включая `enroll_totp` и `confirm_totp` | `16dbed3` |
| N7 | копия удаляет только свои файлы, публикуется через `os.link` без перезаписи | `ef037ac` |
| N8 | в фильтре аудита `sessionid`, `passphrase`, `pass`, `jwt`, `recovery_code`, «пароль», «секрет», «токен» | `4098de8` |
| N9 | сессия сотрудника 30 минут без запросов; `LOGGING` в stderr без текста исключений; `restore` отклоняет `postgres`, `template0`, `template1` | `ef037ac`, `3918653` |

GREEN, код `3918653`: `uv run pytest -q` 326 passed; `ruff check`, `ruff format --check`, `check_arch`, `check_docs`, `makemigrations --check` exit 0. REFACTOR отдельно не делался.

Изменены существующие тесты: `test_login_failures_are_limited` проверяет события по всем счётчикам, а не по единственной строке; `test_staff_journey_under_app_role` вызывает команду с `--yes`.

Оставлено без изменений:
- `bootstrap_admin` не проверяет actor: отказ `forbidden` требует изменения контракта
- `AuditRecord.data` неизменяем только на верхнем уровне: запись каждый раз строится из БД
- email по-прежнему не подтверждается, защита N5 держится на внимании оператора
- переменные `LOGIN_ADDR_LIMIT` и `STAFF_IDLE_TIMEOUT` описаны в `environment.md`, в `.env.example` не добавлены

## Ревью исправлений N5–N9
Тот же независимый агент, диапазон `4a8d5f9..9c5b987`. **Блокирующих находок нет.** R1–R4 затем исправлены по решению владельца, см. ниже; R5–R7 открыты.

| ID | Находка | Проверка ревьюером |
|---|---|---|
| R1 | `config/sessions.py` сам загружает сессию: при недоступной БД `/health/ready` с cookie `sessionid` отвечает 500 вместо 503, регрессия F-ENV-03 | воспроизведено, повторено автором |
| R2 | у сессии сотрудника нет верхнего срока: любой запрос, в том числе `/health/ready`, продлевает её на 30 минут | продление воспроизведено, отсутствие предела по коду |
| R3 | управляющие символы в ФИО принимаются и печатаются `bootstrap_admin` как есть, подтверждение N5 можно подделать; если запись не найдена, команда идёт дальше без вопроса | символы воспроизведены, повторено автором; второе по коду |
| R4 | отказы по лимиту email расходуют лимит адреса: 100 запросов на один email закрывают вход соседям по адресу | воспроизведено |
| R5 | `restore` принимает пустую базу с `OWNER edu_app` или `session_replication_role = replica`; вне модели угроз, проверка из прошлого диапазона | воспроизведено |
| R6 | фильтр аудита пропускает `пароли`, `passcode`, `pin`, `bearer`; слово `pass` ложно отклоняет `pass_rate` | воспроизведено, частично повторено автором |
| R7 | `os.link` не работает на файловых системах без жёстких ссылок | по коду |

Без находок: взаимные блокировки двух счётчиков (600 операций в 16 потоков), смена пользователя в браузере, лог настоящей ошибки подключения, системные базы и файлы параллельной копии, изменения двух старых тестов.

Пробелы в тестах: R1, абсолютный срок сессии, управляющие символы в ФИО, расход лимита адреса отказами по email, параллельная работа двух счётчиков.

Запуски ревьюера: `uv run pytest -q` 326 passed; `ruff check`, `ruff format --check`, `check_arch`, `check_docs` без замечаний.

Не проверял: CI, RED повторно, `makemigrations --check` отдельно, настоящий WSGI-сервер, параллельные копии настоящим `pg_dump`, файловую систему без жёстких ссылок, чистый клон, `.env.example`.

## Исправление R1–R4
Независимое ревью этих изменений проведено позже, см. следующий раздел.

RED, commit `3c614f8`: 11 падений. Тесты R3 в нём ошибочно подставляли текст `\x1b` вместо управляющего символа; исправлено в `e26ae75`, после чего RED по R3 и R4 повторён на коде до их исправления: 7 падений, 1 тест на обычное имя прошёл.

| ID | Исправление | Commit |
|---|---|---|
| R1 | middleware не загружает сессию, которую запрос не читал | `50e3b9f` |
| R2 | общий срок сессии сотрудника 12 часов от входа (`STAFF_SESSION_LIMIT`), бездействие 30 минут; время входа в ключе `authenticated_at` | `50e3b9f` |
| R3 | управляющие и невидимые символы в ФИО отклоняются, команда печатает имя через `repr` и без найденной записи завершается | `1ee079b` |
| R4 | отказ по лимиту email возвращает попытку счётчику адреса | `1ee079b` |

GREEN, код `1ee079b`: `uv run pytest -q` 339 passed; `ruff check`, `ruff format --check`, `check_arch`, `check_docs`, `makemigrations --check` exit 0. REFACTOR отдельно не делался.

Следствия: сессии, открытые до исправления, не имеют времени входа: первое читающее их обращение ещё обслуживается, на ответе сессия удаляется; продлевают сессию только запросы, которые её читают.

## Ревью исправлений R1–R4
Другой независимый агент, диапазон `747ed54..2549517`. **Блокирующих находок нет.** R1 закрыта, R2 и R3 с оговорками, R4 только для последовательных запросов. S1–S4 затем исправлены по решению владельца, см. ниже; S5 открыта.

| ID | Серьёзность | Находка | Проверка |
|---|---|---|---|
| S1 | средняя | R4 обходится параллельными запросами: резерв и возврат попытки адреса идут разными транзакциями, отказы сверх лимита адреса не возвращаются, `throttle.limited` пишется повторно. При значениях по умолчанию нужно около 90 одновременных запросов (расчёт) | воспроизведено на лимитах 2/10, 2/20, 10/40; механизм подтверждён автором по коду |
| S2 | низкая | общий срок сессии проверяется после view: запрос с просроченным или отсутствующим `authenticated_at` ещё обслуживается как сотруднический | воспроизведено; подтверждено автором по коду |
| S3 | низкая | фильтр ФИО отклоняет U+200C, U+200D, U+00AD и пропускает имя из одних U+3164, U+2800 или U+034F, а также категории Co и Cn | воспроизведено |
| S4 | низкая | `bootstrap_admin` печатает email без экранирования; адрес оператор передаёт сам | воспроизведено; подтверждено автором по коду |
| S5 | замечания | сбой не из `AppError` между резервом и возвратом тратит попытки; `STAFF_IDLE_TIMEOUT` не проверяется на 0 и отрицательные значения | по коду |

Пробелы в тестах: параллельные отказы по лимиту email, одно событие `login_addr` на окно, смена окна и исключение между резервом и возвратом, сессия без `authenticated_at`, отказ в обслуживании запроса сверх срока, категории Cs и Zp, допустимые U+200C, U+200D, U+00AD, вывод email.

Запуски ревьюера: `uv run pytest -q tests/modules/identity` 136 passed; пробы в тестовой базе, 9 passed.

Не проверял: полный набор тестов, `ruff`, `check_arch`, `check_docs`, `makemigrations --check`, CI, повторный RED, настоящий WSGI-сервер, страницы в браузере, `.env.example` (чтение отклонено правами).

## Исправление S1–S4
Независимое ревью этих изменений проведено позже, см. следующий раздел.

RED, commit `4906ddf`: 16 падений, 30 тестов тех же двух файлов прошли. Параллельный тест S1 на коде до исправления падал во всех 3 повторах 4 запусков подряд.

| ID | Исправление | Commit |
|---|---|---|
| S1 | оба счётчика входа занимаются в одной транзакции, сначала адрес: при отказе по email попытка адреса возвращается до коммита | `7b560db` |
| S2 | `get_actor` отклоняет сотрудническую сессию с просроченным или отсутствующим `authenticated_at` | `7b560db` |
| S3 | U+200C и U+200D в имени разрешены, U+00AD вырезается, отклоняются Co, Cn и корейские заполнители, в имени нужна хотя бы одна буква | `7b560db` |
| S4 | email в приглашении `bootstrap_admin` выводится через `repr` | `7b560db` |

GREEN, код `7b560db`: `uv run pytest -q` 358 passed; параллельный тест S1 прошёл ещё в 5 запусках; `ruff check`, `ruff format --check`, `check_arch`, `check_docs`, `makemigrations --check` без замечаний. REFACTOR отдельно не делался.

Следствия: входы с одного адреса ждут друг друга на строке его счётчика до коммита резерва, проверка пароля идёт после; имя без букв больше не принимается.

## Ревью исправлений S1–S4
Другой независимый агент, диапазон `origin/main..8e451a5`. **Блокирующих находок нет.** S1, S2 и S4 закрыты, S3 в исходной формулировке с оговорками. T1–T5 открыты.

| ID | Серьёзность | Находка | Проверка |
|---|---|---|---|
| T1 | низкая | `throttle.limited` может записаться несколько раз за окно: успешный вход возвращает попытку, и следующий отказ снова даёт `limit+1`; лимит не обходится, так было и раньше | воспроизведено; подтверждено автором по коду |
| T2 | низкая | рядом с буквой проходят невидимые знаки (U+2800, U+034F, U+17B5, U+FE0F, U+200C и U+200D по краям), имена выглядят одинаково; часть из них `repr` не показывает | воспроизведено; `repr` по коду |
| T3 | низкая | мусор в `authenticated_at` даёт 500 вместо `Unauthenticated`, очень большое значение делает сессию бессрочной; клиент значение подменить не может | воспроизведено; подтверждено автором по коду |
| T4 | замечание | фильтр отклоняет имя с LRM, RLM или BOM по краям, U+200B и символы новее таблиц Unicode в Python; NFC не делается | воспроизведено |
| T5 | замечание, вне диапазона | студенческая сессия после выдачи роли получает роль с `mfa_passed=False`; нынешние проверки прав требуют `mfa_passed` | воспроизведено |

Без находок: взаимные блокировки (стресс-проба login, enroll, confirm, register), `get_or_create` под блокировкой, задержки 40 параллельных входов с одного адреса (медиана 0,81 с против 0,68 с с разных), пути прав по веб-сессии, зависимость health от БД, вывод `bootstrap_admin`.

Пробелы в тестах: одно `throttle.limited` на окно, смена окна, сбой между резервом и возвратом, смешанная конкуренция login и confirm, мусор в `authenticated_at` и граница срока, U+2800 и U+034F рядом с буквой, категория Cs.

Запуски ревьюера: `uv run pytest -q` 358 passed; параллельный тест S1 ещё 8 запусков; RED на `4906ddf` повторён: 16 падений; `ruff check`, `ruff format --check`, `check_arch`, `check_docs`, `makemigrations --check` без замечаний.

Не проверял: CI для `7b560db`, настоящий WSGI-сервер, браузер, чистый клон, лог PostgreSQL.

## Решение владельца
2026-12-05 владелец отметил G2 пройденным и принял открытые неблокирующие находки T1–T5, S5, R5–R7 списком.
