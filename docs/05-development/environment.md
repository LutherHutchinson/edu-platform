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
PostgreSQL слушает только `127.0.0.1:55418`.

Ролей две. Приложение по умолчанию работает под `edu_app` (`POSTGRES_APP_PASSWORD`) и не может менять схему и историю аудита. Миграции идут под владельцем: `DJANGO_DB_ROLE=owner` и `POSTGRES_PASSWORD`. Тесты выбирают владельца сами (`tests/settings_test.py`), права `edu_app` проверяют отдельными подключениями.

Роль `edu_app` создаётся вместе с томом. Для тома, созданного раньше, и после смены `POSTGRES_APP_PASSWORD` скрипт запускается вручную, повторный запуск безопасен:

```bash
docker compose --env-file .env -f deploy/compose.yaml exec db /docker-entrypoint-initdb.d/10-app-role.sh
```
Пароль владельца применяется только при создании тома.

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

Лимиты до реестра лимитов (OQ-W17) меняются переменными `LOGIN_FAILURE_LIMIT`, `REGISTER_LIMIT` (по умолчанию 10) и `THROTTLE_WINDOW` в секундах (900). Адрес клиента берётся из `REMOTE_ADDR`: за прокси это потребует настройки при развёртывании.

## Проверки
Те же проверки выполняет CI (`.github/workflows/ci.yaml`):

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
Импорты в `src/`: модуль из `src/modules/` обращается только к модулям из своих зависимостей в `dependencies.yaml` и только к их `contracts`, `commands`, `queries`, `exceptions`; `config` может ещё подключать `urls`; `shared` не импортирует модули. Динамические импорты и `apps.get_model` проверка не видит.

## Что проверяет check_docs
YAML и JSON, манифест, идентичность инструкций, зависимости и владение сущностями, FK и их поля в модели, сценарии M1a, ссылки на них и упоминание каждого в контрактах, относительные ссылки. Проверка покрытия подтверждает только упоминание, а не полноту контракта.

## Манифест
`manifest.json` хранит контрольные суммы только `sources/`, кроме локальных PDF: эти файлы исторические и меняться не должны. Остальное защищает Git. После осознанного изменения `sources/`:

```bash
uv run python tools/update_manifest.py
```
