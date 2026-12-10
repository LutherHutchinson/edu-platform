# WORK-M1A-016 — отчёт

## Срез 1: очередь входящих соединений runner

Изменено: `runner/edu_runner/server.py` (`request_queue_size = 256` вместо 5 по умолчанию), `tests/runner/test_runner_backlog.py`. Linux ограничивает очередь значением `somaxconn`, на macOS это 128.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/runner/test_runner_backlog.py` | из 120 подключений отвечено 5 |
| GREEN | `pytest tests/runner` | 118 passed |
| Полный набор | `pytest` на стеке `ci-local` | 1972 passed, 11 deselected; ruff, `check_arch`, `check_docs` зелёные |
| Лимиты | `pytest -m load tests/load/test_limits.py`, лимиты по умолчанию | 2 passed |

### Стресс SQL после правки
`pytest -m load tests/load/test_sql.py`, `MAX_RUNNING=64`, `MAX_SESSIONS=80`, три запуска, все 5 passed.

| Сценарий | Было (WORK-M1A-005) | Стало |
|---|---|---|
| 65 SQL-сессий | `unknown` 11 из 65, 17 повторов открытия, Failed по `unknown_share` | `unknown` 0, повторов 0, пик 65, Passed, p95 1,5-1,6 с |
| `SELECT 1`, 60 пользователей | `unknown` до 3,7% | `unknown` 0, Passed, p95 1,1-1,3 с |

Предположение WORK-M1A-005 про очередь соединений подтверждено заменой.

### Транзакция из 4 шагов: причина замедления
Прогоны после правки очереди дали p95 4,1-4,7 с при пороге 2 с, прежняя очередь на том же стенде тоже (4,1-6,1 с). Причина в реестре runner (`registry.sqlite`), а не в очереди.

- `Registry.blocked()` вызывается на каждый запуск, `suspects()` раз в секунду; у таблицы `runs` нет индекса по `status`, поэтому это полный просмотр под общей блокировкой
- Реестр никогда не чистится: после прогонов WORK-M1A-005 (soak) в нём 261 тыс. запусков, 37 МБ. Один `blocked()` занимает около 11 мс
- Под нагрузкой процесс runner занимает около одного ядра (80-98% CPU), потолок около 75 запусков в секунду; одиночный вызов 27 мс
- Замеры WORK-M1A-005 срез 2 сделаны до soak, на почти пустом реестре, поэтому там было быстро

Проверка заменой: частичный индекс `runs (db) WHERE status = 'unknown' AND pid IS NOT NULL` создан на стенде вручную, затем удалён.

| Сценарий, 60 пользователей, p95 | С индексом (2 запуска) | Без индекса |
|---|---|---|
| `SELECT 1` | 0,50-0,60 с, Passed | 1,2-4,0 с, Conditional Pass |
| транзакция из 4 шагов | 2,0-2,3 с, Conditional Pass | 8,2-9,5 с, Failed |

### Правка: индексы реестра
Добавлена в срез 1 по решению владельца 2026-12-10: `runner/edu_runner/registry.py`, два частичных индекса (`runs_suspect`, `sessions_suspect`), тест `tests/runner/test_runner_registry_index.py`. Индексы создаются при старте runner, в том числе на существующем реестре. Это служебный SQLite-файл runner: в учебные базы студентов ничего не добавляется.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/runner/test_runner_registry_index.py` | 3 failed: `SCAN runs`, `SCAN sessions` |
| GREEN | `pytest tests/runner` | 121 passed |
| Полный набор | `pytest` на стеке `ci-local` | 1975 passed, 11 deselected; ruff и `check_arch` зелёные |
| Нагрузка | `pytest -m load tests/load/test_sql.py`, реестр 269 тыс. записей, два запуска | 5 passed |

p95 на том же реестре: `SELECT 1` 0,51-0,59 с (Passed), транзакция из 4 шагов 1,9-2,1 с (Conditional Pass), 65 сессий 1,1-1,3 с без `unknown` (Passed).

## Не сделано и риски
- Реестр runner по-прежнему не чистится и растёт: срок хранения записей нужно решить отдельно, реестр защищает от повторного исполнения SQL
- Очередь проверена на 120 подключениях, 130 на macOS не проверить
- `test_limits.py` рассчитан на лимиты по умолчанию и падает при поднятых

## Срез 2: лимиты runner и учебного кластера

Изменено: `deploy/compose.yaml` (`RUNNER_MAX_SESSIONS=150`, `RUNNER_MAX_RUNNING=130`, значения переопределяются переменными окружения; `max_connections=300` у учебного кластера), сценарий `sql_sessions_peak` (130 сессий) в `scenarios.yaml`, `tests/load/test_sql.py`. Лимиты в коде runner по умолчанию (8 и 32) не менялись.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest -m load -k "stress and peak"`, прежние лимиты compose | 33 отказа `RateLimited` из 130, остальные ждали барьер |
| GREEN | `pytest -m load tests/load/test_sql.py` | 6 passed; 130 сессий открыты одновременно, ошибок и повторов открытия нет |
| Лимит запусков | `pytest -m load tests/load/test_limits.py`, `RUNNER_MAX_RUNNING=8` | 2 passed |
| Полный набор | `pytest` на стеке `ci-local` | 1975 passed, 12 deselected; ruff, `check_arch`, `check_docs` зелёные |

Запрос в сессии: 65 сессий p95 0,9 с, 130 сессий p95 2,0 с (один прогон, порога по времени у стресса нет).

### Решения и риски
- `RUNNER_MAX_RUNNING=130` равен стрессу: меньшее значение даст 429, когда все запускают запрос одновременно. Плата: защита общего кластера от перегрузки слабее, чем при 8
- Платформенной базе на стенде поднят `max_connections=300` временным файлом вне репозитория: 130 потоков драйвера держат по соединению. В репозитории это решает пул, срез 3
- Память и процессы под пиком не измерялись, `mem_limit` и `pids_limit` runner не менялись; замер в срезе 4
- `max_connections=300` проверен только запуском, расчёт памяти кластера под 300 соединений не делался
