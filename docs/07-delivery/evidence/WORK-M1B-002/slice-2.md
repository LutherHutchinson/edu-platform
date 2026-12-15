# WORK-M1B-002, срез 2: протокол и маршрутизация, запрет подмены

Статус: реализовано, ждёт независимого ревью. Срез 1 (адаптер) в PR 84; этот срез стоит на его ветке.

## Объём
- Одна таблица разрешённых пар `(engine, engine_version)` в `modules/environments/contracts.py`; шлюз и тесты берут пары только из неё.
- Шлюз выбирает runner по движку из доверенной записи среды (`target.engine`, `target.engine_version`), студент движок не передаёт.
- Runner знает свой движок и версию; чужой движок или версия отклоняются до записи в реестр.
- Исполнитель SQLite в runner поверх адаптера среза 1: `start`, `wait`, `cancel`, `result` как у PostgreSQL-исполнителя; файл базы только по `(db_name, generation)`, созданием файлов занимается срез 3 (в тестах файл создаётся вручную).
- Схема запроса, контракт, сервис `runner-sqlite` в compose.

Не входит: создание, снимки и восстановление файлов (срез 3), задания и оценивание, проверочные копии SQLite (срез 4), песочница (срез 5), нагрузка.

## Модель угроз
| Угроза | Мера |
|---|---|
| студент или автор задания подставляет движок или версию | поля берутся из записи среды на сервере; шлюз сверяет пару с таблицей, runner сверяет с собственным движком и версией |
| запрос SQLite попадает в PostgreSQL-runner и наоборот | отдельные экземпляры; runner отклоняет чужой движок `engine_mismatch` до записи в реестр |
| имя базы или поколение превращается в путь | имя только по `env_[0-9a-f]{16}`, поколение целое от 1, путь собирается из них и проходит проверку внутри корня адаптера |
| режим сессии с открытой транзакцией для SQLite | отклоняется `session_unsupported`; маршруты `/v1/sessions` в SQLite-runner отвечают 404 |
| результат запроса, исход которого неизвестен, записывается как ошибка студента | после старта процесса сбой адаптера даёт `unknown`, не `infra_error` |
| проверочная копия SQLite до среза 4 | шлюз отклоняет пару `(sqlite, CHECK)` |

## Критерии
| # | Критерий |
|---|---|
| R1 | таблица пар содержит `postgresql` и `sqlite`; маршрут для неизвестного движка, чужой версии, другого регистра или пробелов, не строки отклоняется |
| R2 | шлюз маршрутизирует `postgresql` в прежние runner (практика и проверка), `sqlite` в SQLite-runner; `(sqlite, check)` отклоняется |
| R3 | отклонённая пара не вызывает runner: запуск завершается `infra_error` с кодом `engine_not_allowed`, запись и аудит остаются |
| R4 | в теле запроса к runner движок и версия равны записи среды |
| R5 | SQLite-runner принимает `engine=sqlite` с версией своей сборки; PostgreSQL-запрос, чужая версия отклоняются 409 `engine_mismatch` и ничего не записывают в реестр; обратное для PostgreSQL-runner |
| R6 | `mode=session` и маршруты сессий в SQLite-runner отклоняются |
| R7 | результат SQLite-запроса идёт в том же виде, что у PostgreSQL (`columns`, `rows`, `row_count`, `truncated`) и принимается клиентом шлюза |
| R8 | статусы: `ok`, `succeeded`; `sql_error`, `sql_error`; `limit`, `sql_error` с кодом `limit`; `timeout`, `cancelled` с кодом `timeout`; `cancelled`, `cancelled`; сбой до старта процесса, `infra_error`; сбой после старта, `unknown` |
| R9 | лимиты запроса ограничиваются потолками runner |
| R10 | повтор с тем же `execution_id` возвращает тот же результат и не исполняется второй раз; старое поколение отклоняется `stale_generation`; отмена работает |
| R11 | путь к файлу базы собирается только из `(db_name, generation)`; отсутствующий файл, обход и чужое имя не создают файл; ответ `infra_error` с кодом `bad_database_path` |
| R12 | `ENGINE_VERSIONS["sqlite"]` совпадает с SQLite образа runner (проверка в образе) |
| R13 | схема запроса допускает оба движка; compose содержит `runner-sqlite` без сети наружу, с read-only корнем, `no-new-privileges`, без capability |

## Результат
Код: `src/modules/execution/routing.py`, `execution/runner.py`, `commands.py`, `queries.py`; `environments/contracts.py` (таблица пар, `PROVISIONED_ENGINES`); `runner/edu_runner/{server,config,__main__}.py`, `runner/edu_runner/sqlite/executor.py`; схема запроса, `deploy/compose.yaml`, `.github/workflows/ci.yaml`, `docs/05-development/environment.md`. Тесты: `tests/modules/execution/test_engine_routing.py`, `tests/runner_sqlite/test_sqlite_{server,deploy}.py`.

### RED и GREEN
- RED: тесты и критерии закоммичены до кода (`c0b7590`); падали на отсутствии модулей `routing` и `edu_runner.sqlite.executor`, схемы и сервиса compose.
- GREEN: в образе runner (Python 3.13.18, SQLite 3.46.1, пользователь без прав, read-only, без сети) проходят все 214 тестов `tests/runner_sqlite`, включая сверку `ENGINE_VERSIONS["sqlite"]` с версией образа (`EDU_RUNNER_IMAGE=1`). На ноутбуке с Django проходят тесты шлюза и `tests/runner_sqlite` (253 вместе с маршрутизацией шлюза).
- Сквозная проверка: образ собран из `runner/`, запущен `python -m edu_runner` с `RUNNER_ENGINE=sqlite` в контейнере с `--read-only --cap-drop ALL --no-new-privileges`, запрос по HTTP с capability вернул результат `SELECT sum(a)`.

### Критерии
| # | Результат |
|---|---|
| R1 | таблица пар в `ENGINE_VERSIONS`; чужой движок, версия, регистр, пробелы, не строка отклоняются (`EngineRefused`) |
| R2 | `postgresql` идёт в прежние runner, `sqlite` в `SQLITE_RUNNER_URL` со своим ключом; `(sqlite, check)` отклонена |
| R3 | отклонённая пара не вызывает runner, запуск завершается `infra_error` с кодом `engine_not_allowed` |
| R4 | движок и версия в запросе берутся только из записи среды; в `run` параметров движка нет |
| R5 | чужой движок и версия дают 409 `engine_mismatch` до записи в реестр; синтаксически неверный движок 400 |
| R6 | `session` в SQLite-runner даёт 409 `session_unsupported`, маршруты сессий 404; шлюз не открывает сессии для не-PostgreSQL |
| R7 | форма результата как у PostgreSQL; тип столбца SQLite пустая строка (движок типов результата не даёт) |
| R8 | отображение статусов в `outcome`: `ok`, `sql_error`, `limit` (sql_error с кодом `limit`), `timeout` и `cancelled` (cancelled с кодом), сбой до старта `infra_error`, после старта `unknown` |
| R9 | потолки runner ограничивают запрос (тест на срок) |
| R10 | повтор не исполняется дважды, старое поколение отклоняется, отмена работает |
| R11 | путь только из `(db_name, generation)`; неверное имя 400, отсутствующий файл, симлинк `bad_database_path`, новый файл не создаётся |
| R12 | версия SQLite образа совпадает с `ENGINE_VERSIONS["sqlite"]` (3.46.1), проверено в образе |
| R13 | схема допускает оба движка и запрещает `session` для SQLite; `runner-sqlite` в compose: read-only, `cap_drop ALL`, `no-new-privileges`, внутренняя сеть, без кластера, собственный шлюз и ключ |

### Решения реализации
- `PROVISIONED_ENGINES = (postgresql,)`: шаблон и среда с движком `sqlite` не создаются, пока срез 3 не научит создавать файлы; иначе провижинер создал бы базу PostgreSQL.
- Лимиты адаптера, которые запрос не задаёт (`max_sql`, `max_length`, `heap_bytes`, `mem_bytes`), заданы в `DEFAULTS` исполнителя; нагрузка в M1b не измерялась.
- `row_count` для команд без результата равен 0: адаптер не возвращает число изменённых строк.
- Для проверочных копий SQLite (срез 4) нужен отдельный runner; до него пара `(sqlite, check)` отклоняется.
- Существующий тест `test_capability_lifetime_comes_from_the_settings` изменён: `client` теперь принимает движок и версию.

### Не проверено
- запуск `docker compose up` целиком (сервисы и шлюз проверены статически и контейнером runner)
- нагрузка и число процессов при 120 одновременных запросах
- восстановление после перезапуска runner на томе SQLite
- независимое ревью среза
