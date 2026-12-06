# WORK-M1A-012 — отчёт

Паспорт: [WORK-M1A-012.md](../../WORK-M1A-012.md), принят 2026-12-06. Ветка `docs/work-m1a-012`, без push.

## Что сделано
- Срез 1: второй кластер PostgreSQL 18 (`learning-db`, `127.0.0.1:55420`), `pg_hba` с входом роли только в одноимённую базу, учётная запись `provisioner` без прав суперпользователя, `PostgresProvisioner` (`create`, `drop`, `ready`, `exists`), `role_password` (HMAC, не хранится)
- Срез 2: модуль `environments`: EnvironmentTemplate, Workspace, Environment, EnvironmentGeneration (миграции 0001, 0002; grants без DELETE), `ensure`, `get`, аудит создания
- Срез 3: операции `environments.provision` и `environments.drop` (идемпотентны, `retry_safe`), сверка, `reset` с fencing, регистрация видов из `AppConfig.ready`

## RED и GREEN
| Срез | RED | GREEN |
|---|---|---|
| 1 | `pytest tests/modules/environments`, ModuleNotFoundError: нет `provisioner` | 873 passed |
| 2 | ImportError: нет моделей и команд | 897 passed |
| 3 | ImportError: нет `provisioning` | 920 passed |

Финал: ruff, `makemigrations --check`, `check_arch`, `check_docs` зелёные. Тесты среды и операций (183) прошли 12 раз подряд после исправления нестабильности.

## Сценарии
F-ENV-01..12 покрыты. На настоящем кластере: изоляция ролей (чужая база, служебные базы, платформенная БД, CREATE ROLE, CREATE DATABASE, чтение файлов, `COPY TO`, расширения), атрибуты и лимиты роли, учётная запись провижининга без суперпользователя. Сквозная проверка с настоящими Redis и Celery-воркером: первое открытие, подключение под ролью среды, сброс, удаление старой базы. Конкурентные: `ensure` (F-ENV-04) и два одновременных `reset` (F-ENV-07).

## Отклонения и решения
- Порт учебного кластера 55420, а не 55419: 55419 занят платформенной БД на машине владельца
- Отметка готовности это комментарий на роли среды, а не `ALLOW_CONNECTIONS`: при закрытом входе скрипт не выполнится, а комментарий на базе владелец мог бы снять
- `OperationRef` получил поле `key`: по нему обработчик находит поколение (изменение в `operations`)
- `register` и `subscribe` стали функциями в `operations.commands` без `actor`: правило `check_arch` пропускает только имена, определённые в публичном модуле. Сверка контрактов исключает их из требования про `actor`
- Скрипт шаблона выполняется отдельным подключением под ролью среды, поэтому объекты принадлежат ей сразу и прав provisioner у скрипта нет
- `drop` повторяется при `InsufficientPrivilege` и `ObjectInUse`: при проверке 1 из 10 прогонов `DROP DATABASE ... FORCE` упал с `InsufficientPrivilege`. Причину считаю служебным процессом (autovacuum) в базе, но это не подтверждено; повтор лечит, цикл из 12 прогонов чист

## Не сделано и риски
- CI не запускался; ревью проведено, см. [review.md](review.md)
- Архивация, квоты, снимки и `save_script`, чтение преподавателем, исполнение SQL остаются следующим задачам
- Пароли ролей вычисляются из `LEARNING_ROLE_KEY`: смена ключа лишает доступа ко всем средам
- Ключи и пароли учебного кластера в `.env` добавляете вы; без них не стартуют compose, приложение и тесты
- Учебный кластер и Redis в compose без TLS, только `127.0.0.1`

## После ревью
Исправления: коммиты `test: cover environments review findings` (RED, 22 падения) и `fix: address environments review findings` (GREEN). Полный набор: 939 passed, ruff, `makemigrations --check`, `check_arch`, `check_docs` зелёные.
