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
В `.env` заполнить `DJANGO_SECRET_KEY` и `POSTGRES_PASSWORD` случайными строками: значений по умолчанию нет. Приложение само `.env` не читает, его подставляет uv:

```bash
export UV_ENV_FILE=.env
```

## База данных
```bash
docker compose --env-file .env -f deploy/compose.yaml up -d --wait
```
```bash
uv run python manage.py migrate
```
PostgreSQL слушает только `127.0.0.1:55418`. Пароль применяется при первом создании тома: после его смены том нужно пересоздать.

## Запуск
```bash
uv run python manage.py runserver
```
Готовность: `GET /health/ready`, 200 при доступной БД, иначе 503.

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
