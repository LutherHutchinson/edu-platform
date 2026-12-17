# Окружение разработки

Django и PostgreSQL 18 для платформы (WORK-M0-009). Runner и учебные СУБД сюда пока не входят.

Нужны Git, Docker с Compose и [uv](https://docs.astral.sh/uv/) 0.11.16 или новее. Версия Python закреплена в `.python-version`, зависимости в `uv.lock`, образ PostgreSQL в `deploy/compose.yaml` по digest.

## Установка
```bash
uv sync --locked
```
```bash
cp .env.example .env
```
В `.env` заполнить `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `POSTGRES_APP_PASSWORD` и `TOTP_ENCRYPTION_KEY` случайными строками: значений по умолчанию нет. Приложение само `.env` не читает, его подставляет uv:

```bash
export UV_ENV_FILE=.env
```

## База данных
```bash
docker compose --env-file .env -f deploy/compose.yaml up -d --wait
```
```bash
DJANGO_DB_ROLE=owner uv run python manage.py migrate
```
PostgreSQL слушает только `127.0.0.1:55418`. Compose отключает запись упавших запросов и `DETAIL` в лог сервера: в них бывают хеши паролей и персональные данные. Те же настройки нужны на любом сервере вне Compose.

Ролей две. Приложение по умолчанию работает под `edu_app` (`POSTGRES_APP_PASSWORD`) и не может менять схему и историю аудита. Миграции идут под владельцем: `DJANGO_DB_ROLE=owner` и `POSTGRES_PASSWORD`. Тесты выбирают владельца сами (`tests/settings_test.py`), права `edu_app` проверяют отдельными подключениями.

Роль `edu_app` создаётся вместе с томом. Для тома, созданного раньше, и после смены `POSTGRES_APP_PASSWORD` скрипт запускается вручную, повторный запуск безопасен:

```bash
docker compose --env-file .env -f deploy/compose.yaml exec db /docker-entrypoint-initdb.d/10-app-role.sh
```
Пароль владельца применяется только при создании тома.

## Учебный кластер
Учебные базы студентов живут на втором сервере PostgreSQL 18 (`learning-db` в `deploy/compose.yaml`), отдельно от платформенного: `127.0.0.1:55420`, свои учётные записи. В `.env` добавить три значения, случайные строки без значений по умолчанию:
- `POSTGRES_LEARNING_PASSWORD`: пароль суперпользователя учебного кластера, нужен только контейнеру
- `LEARNING_PROVISIONER_PASSWORD`: пароль учётной записи `provisioner` (`CREATEDB`, `CREATEROLE`, не суперпользователь), под ней платформа создаёт базы и роли сред
- `LEARNING_ROLE_KEY`: ключ, из которого считаются пароли ролей сред; пароли нигде не хранятся
- `LEARNING_RUNNER_PASSWORD`: пароль учётной записи `runner_control` (`pg_signal_backend`, прав на данные нет); создаётся скриптом `deploy/initdb-learning/10-provisioner.sh` только на новом томе. Для существующего тома выполните скрипт вручную: `docker compose exec -e POSTGRES_USER=postgres learning-db bash /docker-entrypoint-initdb.d/10-provisioner.sh`, затем `SELECT pg_reload_conf()` (строка для `runner_control` добавлена в `pg_hba.conf`)
- `RUNNER_CAPABILITY_KEY`: ключ подписи capability для сервиса runner (`docker compose up runner`, порт `127.0.0.1:55430`); нужен compose и платформе при вызове runner
- `FILES_ROOT` (необязательная, по умолчанию `var/files` в корне): каталог файлов storage; входит в резервные копии (WORK-CR-014)
- `FILES_MAX_MB` (необязательная, 20): предел одного файла (OQ-W17)
- `PLATFORM_TIME_ZONE` (необязательная, `Europe/Moscow`): пояс вуза, в нём вводят и видят время; в базе время в UTC
- `ENVIRONMENT_IDLE_DAYS` (необязательная, 14): через сколько дней без активности удаляется база одиночной практики
- `LEARNING_DB_QUOTA_MB` (необязательная, 50): квота учебной базы студента; меньше `SNAPSHOT_MAX_SIZE`, чтобы базу в пределах квоты можно было отправить (OQ-W17)
- `RUNNER_URL` (необязательная, по умолчанию `http://127.0.0.1:55430`) и `EXECUTION_WAIT_MS`, `EXECUTION_TIMEOUT_MS`, `EXECUTION_MAX_ROWS`, `EXECUTION_MAX_BYTES`: адрес runner и параметры запроса, которые модуль `execution` передаёт в runner (2000 мс, 5000 мс, 1000 строк, 1 000 000 байт); значения консервативные и не продуктовые (OQ-W17)
- Лимиты runner (необязательные, `RUNNER_*`): `MAX_RUNNING` (8), `MAX_SESSIONS` (32), `SESSION_TTL` (50 с, не больше `idle_in_transaction_session_timeout` роли среды), потолки запроса `MAX_TIMEOUT_MS` (30000), `MAX_ROWS` (10000), `MAX_BYTES` (5000000), `MAX_WAIT_MS` (30000); значения консервативные и не считаются продуктовыми (OQ-W17)

Роль `provisioner` создаётся вместе с томом. Для тома, созданного раньше, скрипт запускается вручную, повторный запуск безопасен:

```bash
docker compose --env-file .env -f deploy/compose.yaml exec learning-db /docker-entrypoint-initdb.d/10-provisioner.sh
```
Вход ролей сред разрешён только в одноимённую базу (`deploy/learning-pg_hba.conf`). Без этих переменных не стартуют ни compose, ни приложение, ни тесты.

## Кластер проверок
`check-db` в `deploy/compose.yaml` (`127.0.0.1:55421`) это физическая копия учебного кластера для скрытых проверок (WORK-M1A-025). Копирует сценарий `deploy/check-db.sh`: при каждом старте контейнера и по запросу платформы, но не чаще интервала. Всем ролям копии, кроме `postgres`, `provisioner` и `runner_control`, вход закрыт.
Запросы в `check-db` выполняет `check-runner` (тот же образ, что `runner`): он в отдельной `internal`-сети, его порт `127.0.0.1:55431` отдаёт `check-runner-gate`. Без двух переменных ниже не стартуют ни compose, ни приложение.
- `CHECK_RUNNER_PASSWORD`: пароль `runner_control` в копии; `check-db.sh` ставит его вместо учебного, поэтому студенческий runner в `check-db` не входит
- `CHECK_RUNNER_CAPABILITY_KEY`: ключ подписи capability для `check-runner`, отдельный от `RUNNER_CAPABILITY_KEY`
- `CHECK_RUNNER_URL`, `CHECK_RUNNER_PORT` (необязательные, `http://127.0.0.1:55431` и `55431`): адрес для платформы и порт прокси
- `SQLITE_RUNNER_CAPABILITY_KEY`: ключ подписи capability для `runner-sqlite`, отдельный от ключей двух остальных runner; обязателен.
- `SQLITE_RUNNER_URL`, `SQLITE_RUNNER_PORT` (необязательные, `http://127.0.0.1:55432` и `55432`): адрес и опубликованный порт `runner-sqlite-gate`.
- `LEARNING_REPLICATION_PASSWORD`: пароль роли `replicator`, которой `check-db` читает учебный кластер; обязательна для compose
- `CHECK_COPY_MIN_INTERVAL` (необязательная, 300): минимум секунд между копиями; тестам нужно не больше 30, в CI стоит 10. Значение читают и compose, и тесты
- `CHECK_DB_HOST`, `CHECK_DB_PORT` (необязательные, `127.0.0.1` и `55421`): адрес для платформы

Тесты кластера проверок также читают `POSTGRES_LEARNING_PASSWORD`, `LEARNING_RUNNER_PASSWORD` и `LEARNING_REPLICATION_PASSWORD`.

На томе учебного кластера, созданном раньше, роли `replicator` нет. Добавьте переменную в `.env`, пересоздайте `learning-db`, выполните скрипт и поднимите `check-db`:
```bash
docker compose --env-file .env -f deploy/compose.yaml up -d --wait --force-recreate learning-db
```
```bash
docker compose --env-file .env -f deploy/compose.yaml exec -e POSTGRES_USER=postgres learning-db bash /docker-entrypoint-initdb.d/10-provisioner.sh
```
```bash
docker compose --env-file .env -f deploy/compose.yaml up -d --wait check-db
```

## Очередь задач
Redis поднимается тем же `docker compose up`, слушает только `127.0.0.1:56379` и ничего не сохраняет на диск: это очередь доставки Celery, состояние операций хранится в PostgreSQL. Адрес задаётся `REDIS_URL`. Тесты используют базу Redis 1 и требуют запущенного Redis.

Воркер и планировщик:
```bash
uv run celery -A config worker -l info
```
```bash
uv run celery -A config beat -l info
```

## Запуск
```bash
uv run python manage.py runserver
```
Готовность: `GET /health/ready`, 200 при доступной БД, иначе 503.

Страницы: `/register`, `/login`, `/totp`. Cookie выдаются с флагом `Secure`: на `http://localhost` вход работает в Chrome и Firefox, в Safari может не работать.

Первый администратор: зарегистрироваться на `/register`, выполнить команду, затем привязать устройство на `/totp`. Команда работает, только пока нет ни одного admin:

```bash
uv run python manage.py bootstrap_admin <email>
```

Команда показывает ФИО и дату регистрации найденной записи и ждёт подтверждения: email не подтверждается письмом, поэтому убедитесь, что запись ваша. Для запуска без терминала есть `--yes`.

## Настройка курса
`courses_setup` выполняется от имени admin: спрашивает пароль и код TOTP, печатает UUID созданного. Один запуск, один вход; уже принятый код повторно не годится, перед следующим запуском дождитесь нового.

```bash
uv run python manage.py courses_setup group --admin-email <email> --code <код> --title <название> --year <год>
```
```bash
uv run python manage.py courses_setup course --admin-email <email> --code <код> --title <название>
```
```bash
uv run python manage.py courses_setup release --admin-email <email> --course <uuid курса>
```
```bash
uv run python manage.py courses_setup offering --admin-email <email> --release <uuid релиза> --title <название> --starts <ГГГГ-ММ-ДД> --ends <ГГГГ-ММ-ДД> --group <uuid группы>
```
```bash
uv run python manage.py courses_setup teacher --admin-email <email> --offering <uuid потока> --email <email преподавателя> --group <uuid группы>
```

Автор материалов (роль `content`) назначается так же, после этого он привязывает устройство на `/totp` и работает на странице `/materials`:
```bash
uv run python manage.py courses_setup content --admin-email <email> --code <код> --email <email автора>
```

Лимиты неудачных вводов кода вступления за `THROTTLE_WINDOW`: `JOIN_FAILURE_LIMIT` на пользователя (10) и `JOIN_ADDR_LIMIT` с адреса (100).

Страницы после входа: студент `/courses/join`, преподаватель `/teaching`.

`--group` в `offering` повторяется для нескольких групп, в `teacher` без него назначение действует на весь поток. Преподаватель должен быть зарегистрирован, после назначения он привязывает устройство на `/totp`.

Лимиты до реестра лимитов (OQ-W17) меняются переменными `LOGIN_FAILURE_LIMIT` (на email), `REGISTER_LIMIT` (по умолчанию 10), `LOGIN_ADDR_LIMIT` (неудачные входы с адреса, 100) и `THROTTLE_WINDOW` в секундах (900). Сессия сотрудника завершается после `STAFF_IDLE_TIMEOUT` секунд бездействия (1800) и в любом случае через `STAFF_SESSION_LIMIT` секунд после входа (43200). Адрес клиента берётся из `REMOTE_ADDR`: за прокси это потребует настройки при развёртывании.

## Копия и восстановление
Инструмент вызывает `pg_dump` и `pg_restore` внутри контейнера, поэтому клиент PostgreSQL на машине не нужен. Команды выполняются из корня репозитория с `UV_ENV_FILE=.env`.

```bash
mkdir -p -m 700 backups
```
```bash
uv run python tools/db_backup.py backup backups/edu.dump
```
```bash
uv run python tools/db_backup.py restore backups/edu.dump --into edu_restored
```
Восстановление идёт только в новую или пустую базу и одной транзакцией. Базы инструмент не удаляет и не очищает: после неудачи может остаться созданная пустая база. Перейти на восстановленную базу: задать `POSTGRES_DB=edu_restored` в `.env`.

Рядом с копией лежит файл `.sha256`, переносить их нужно вместе. Сумма ловит повреждение, но не защищает от намеренной подмены.

На новом сервере сначала нужна роль `edu_app`: она общая для кластера и в копию не входит. Её создаёт `10-app-role.sh` вместе с томом, без роли восстановление завершится ошибкой.

Копия не зашифрована: в ней персональные данные, хеши паролей, сессии и зашифрованные секреты TOTP. `TOTP_ENCRYPTION_KEY` в копию не входит, хранить его нужно отдельно, иначе после восстановления сотрудники не войдут. Расписания, внешнего хранения, RPO и RTO пока нет: они нужны до пилота.

## Проверки
Те же проверки выполняет CI (`.github/workflows/ci.yaml`). Тесты там идут тремя задачами, каждая на своём стенде: каталоги двух перечислены в `ENVIRONMENTS_TESTS` и `WORKFLOWS_TESTS`, третья берёт всё остальное из `tests`. Локально:

```bash
uv run ruff check .
```
```bash
uv run ruff format --check .
```
```bash
uv run pytest -q
```
```bash
uv run python manage.py makemigrations --check --dry-run
```
```bash
uv run python tools/check_arch.py
```
```bash
uv run python tools/check_docs.py
```

## Что проверяет check_arch
Импорты в `src/`: модуль из `src/modules/` обращается только к модулям из своих зависимостей в `dependencies.yaml` и только к их `contracts`, `commands`, `queries`, `exceptions`, причём только к именам, которые эти файлы объявляют сами или берут из `shared` и своих `contracts` и `exceptions`; `config` может ещё подключать `urls`; `shared` не импортирует модули. Динамические импорты и `apps.get_model` проверка не видит.

## Что проверяет check_docs
YAML и JSON, манифест, идентичность инструкций, зависимости и владение сущностями, FK и их поля в модели, сценарии M1a, ссылки на них и упоминание каждого в контрактах, относительные ссылки. Проверка покрытия подтверждает только упоминание, а не полноту контракта.

## Манифест
`manifest.json` хранит контрольные суммы только `sources/`, кроме локальных PDF: эти файлы исторические и меняться не должны. Остальное защищает Git. После осознанного изменения `sources/`:

```bash
uv run python tools/update_manifest.py
```
