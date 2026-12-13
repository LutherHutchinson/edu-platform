# edu-platform

[![CI](https://github.com/LutherHutchinson/edu-platform/actions/workflows/ci.yaml/badge.svg)](https://github.com/LutherHutchinson/edu-platform/actions/workflows/ci.yaml)

Учебная веб-платформа для практико-ориентированного преподавания IT-дисциплин в вузе: интерактивные учебные среды, автоматическая и экспертная оценка, учебные и курсовые проекты. Это не универсальная LMS. Первой реализуется пилотная дисциплина.

Проект в разработке, для эксплуатации не готов. Пилот планируется на всей платформе, минимум для него: Python, SQL и терминал ([WORK-CR-006](docs/01-product/change-requests/WORK-CR-006-full-platform-pilot.md)).

## Статус

Версия документации: baseline 0.9.6 (черновик, версия 1.0 не утверждена). Состояние на декабрь 2026.

Работает:

- регистрация, вход, TOTP для сотрудников, настройки учётной записи, сброс пароля преподавателем;
- группы, курсы, потоки, вступление по коду с подтверждением, перевод между группами;
- лекции и справочник по предметам и темам;
- SQL-практика: задание, черновик, подсветка и подсказки, запуск запроса в личной базе студента на PostgreSQL;
- проверка и оценка работ преподавателем.

Реализовано, но по умолчанию выключено:

| Функция | Флаг | Критерий | Состояние |
|---|---|---|---|
| Отправка работы со снимком БД | `SUBMIT_WITH_DB_ENABLED=1` | G1-06 | пройден, на странице отправка появляется только вместе с `ASSESSMENT_ENABLED` ([лист](docs/07-delivery/evidence/gates/g1-06.md)) |
| Автоматическая оценка | `ASSESSMENT_ENABLED=1` | G1-07 | пройден в локальном объёме, включение ждёт замера копирования на сервере ([лист](docs/07-delivery/evidence/gates/g1-07.md)) |

Пока нет:

- экранов для создания лекций и заданий;
- Python, Notebook, терминала и SQLite;
- расписания и внешнего хранения резервных копий, настроек развёртывания на сервере.

Из критериев G1 для M1a пройдены G1-01 (изоляция PostgreSQL), G1-06 (снимки), G1-07 (оценивание, локальный объём) и G1-08 (идемпотентность асинхронных операций). Нагрузочный критерий G1-09 блокирует пилот. Актуальные статусы: [quality-gates.yaml](docs/06-quality/quality-gates.yaml), задачи: [backlog.yaml](docs/07-delivery/backlog.yaml).

## Стек

Python 3.13, Django 6.1 (модульный монолит), PostgreSQL 18, Celery и Redis, HTMX. Зависимости управляются [uv](https://docs.astral.sh/uv/), сервисы поднимаются Docker Compose.

SQL студента не исполняется в Django: его выполняет отдельный сервис `runner` на учебном кластере, отделённом от базы платформы. Скрытые проверки идут на физической копии этого кластера (`check-db`).

## Быстрый старт

Нужны Git, Docker с Compose и uv 0.11.16 или новее.

```bash
uv sync --locked
```
```bash
cp .env.example .env
```

Заполните в `.env` случайными строками, значений по умолчанию нет: `DJANGO_SECRET_KEY`, `TOTP_ENCRYPTION_KEY`, `POSTGRES_PASSWORD`, `POSTGRES_APP_PASSWORD`, `POSTGRES_LEARNING_PASSWORD`, `LEARNING_PROVISIONER_PASSWORD`, `LEARNING_ROLE_KEY`, `LEARNING_RUNNER_PASSWORD`, `LEARNING_REPLICATION_PASSWORD`, `RUNNER_CAPABILITY_KEY`. Назначение каждой описано в [environment.md](docs/05-development/environment.md).

```bash
export UV_ENV_FILE=.env
```
```bash
docker compose --env-file .env -f deploy/compose.yaml up -d --wait
```
```bash
DJANGO_DB_ROLE=owner uv run python manage.py migrate
```
```bash
uv run python manage.py runserver
```

Проверка готовности: `GET /health/ready`. Cookie выдаются с флагом `Secure`, поэтому на `http://localhost` используйте Chrome или Firefox.

Фоновые задачи запускаются в отдельных терминалах (в каждом нужен `export UV_ENV_FILE=.env`):

```bash
uv run celery -A config worker -l info
```
```bash
uv run celery -A config beat -l info
```

Для автоматической оценки нужен второй воркер, иначе проверки останутся в очереди:

```bash
uv run celery -A config worker -Q assessment -n assessment@%h -l info
```

Дальше: зарегистрируйтесь на `/register`, назначьте первого администратора и настройте курс по [инструкции](docs/05-development/environment.md#настройка-курса).

```bash
uv run python manage.py bootstrap_admin <email>
```

## Проверки

Тестам нужны запущенные сервисы Compose и `CHECK_COPY_MIN_INTERVAL` не больше 30 в `.env`. Те же проверки выполняет [CI](.github/workflows/ci.yaml).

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

Нагрузочные измерения исключены из обычного прогона и запускаются отдельно: `pytest -m load`. Они тяжёлые, на ноутбуке их лучше не запускать.

## Структура

| Путь | Содержимое |
|---|---|
| `src/modules/` | предметные Django-приложения; обращаются друг к другу только через публичные `contracts`, `commands`, `queries` |
| `src/workflows/` | сценарии и страницы, объединяющие несколько модулей |
| `src/config/`, `src/shared/` | настройки, маршруты и общий код |
| `runner/` | сервис исполнения SQL |
| `deploy/` | Compose и скрипты инициализации кластеров |
| `tests/`, `tools/` | тесты, проверки архитектуры и документов, резервные копии |
| `poc/` | эксперименты, не production-код |
| `sources/` | исторические материалы, не действующие требования; PDF РПД хранятся только локально |

## Документация

- [Продукт](docs/01-product/): PRD, требования, приёмочные сценарии, change requests.
- [Архитектура](docs/02-architecture/): модули, зависимости, владение данными, контракты, ADR.
- [Разработка](docs/05-development/): окружение, метод, gates, правила агентов.
- [Качество](docs/06-quality/): PoC, quality gates, fitness tests.
- [Поставка](docs/07-delivery/): паспорта задач, backlog, доказательства.

Источник истины: этот репозиторий. Модель данных и контракты M1a приняты без независимого ревью. Разделы, перенесённые из стенограмм, неполны: стенограммы блоков 1–16 утрачены, 17–30 восстановлены по сводке.

## Участие в разработке

Проект ведёт один разработчик с ИИ. Порядок работы: паспорт задачи, тесты, реализация, независимое ревью, quality gate ([метод](docs/05-development/development-method.md)). Изменения идут через ветки `feature/`, `fix/`, `docs/` и pull request.

Инструкции для ИИ-агентов: `AGENTS.md` (канонический) и его побайтовая копия `CLAUDE.md`.
