# Окружение разработки

Пока это окружение проверок документации. Django, PostgreSQL и runner добавляются на этапе Foundation (WORK-M0-009).

Нужны Git и [uv](https://docs.astral.sh/uv/) 0.11.16 или новее. Версия Python закреплена в `.python-version`, зависимости в `uv.lock`.

## Установка
```bash
uv sync --locked
```

## Проверки
Те же команды выполняет CI (`.github/workflows/docs.yaml`):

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
uv run python tools/check_docs.py
```

## Что проверяет check_docs
YAML и JSON, манифест, идентичность инструкций, зависимости и владение сущностями, FK и их поля в модели, сценарии M1a, ссылки на них и упоминание каждого в контрактах, относительные ссылки. Проверка покрытия подтверждает только упоминание, а не полноту контракта.

## Манифест
`manifest.json` хранит контрольные суммы только `sources/`, кроме локальных PDF: эти файлы исторические и меняться не должны. Остальное защищает Git. После осознанного изменения `sources/`:

```bash
uv run python tools/update_manifest.py
```
