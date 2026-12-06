# WORK-M1A-013 — Модуль execution

Статус: принят владельцем 2026-12-06 вместе с решениями 1-6 как рекомендовано. Идентификатор временный.

- Релиз: M1a. Владелец: владелец проекта, исполнитель: агент
- Применимые инструкции: [AGENTS.md](../../AGENTS.md), локальных нет
- Версии спецификаций: `main`, `7aa56f7`
- Предусловия из бэклога выполнены: [WORK-M1A-001](WORK-M1A-001.md) (runner), [WORK-M1A-012](WORK-M1A-012.md) (среды)
- Задача выделена из WORK-M1A-001 по решению владельца 2026-12-06

## Цель
Дать платформе модуль `execution`: владелец среды запускает SQL в режимах Statement и Session, получает результат или `accepted` с опросом статуса, может отменить запрос; запуски фиксируются до обращения к runner, повтор отправки в runner не выполняется ни для какого статуса, неизвестный исход сверяется только чтением. Модуль единственный, кто знает имя базы среды и ходит в runner.

## Требования и контракты
- AC-007-01..09, 11, 14..16 из [WORK-FR-007](../01-product/acceptance/m1a/WORK-FR-007.md); AC-007-10, 12, 13 в части платформы; AC-006-07 в части отказа устаревшему поколению
- [Контракты](../02-architecture/contracts/runtime-and-files.md): раздел execution; [протокол runner](../02-architecture/contracts/runner.md)
- [Модель данных](../02-architecture/data-model/runtime-and-files.md): SQLSession, ExecutionJob, ExecutionAttempt, ExecutionResult
- [Паспорт модуля](../02-architecture/modules/execution.md), [WORK-ADR-001](../02-architecture/adr/WORK-ADR-001-sql-execution.md), [WORK-ADR-003](../02-architecture/adr/WORK-ADR-003-execution-registry.md)
- Опирается на готовый runner ([review](evidence/WORK-M1A-001/review.md)): первый запрос нового поколения должен прийти раньше обращений со старым
- [Метод разработки](../05-development/development-method.md), [security](../02-architecture/security.md)

## Модули
| Модуль | Профиль | Используемые зависимости | Объём |
|---|---|---|---|
| execution | L3 | environments, audit, identity | модели, `run`, `get`, `cancel`, `open_session`, `close_session`, клиент runner, выпуск capability |
| environments | L3 | | один запрос `target` для execution |
| config | вне профилей | execution | настройки runner |

`operations` не используется: интерактивные запуски идут напрямую по [WORK-ADR-001](../02-architecture/adr/WORK-ADR-001-sql-execution.md). `storage` в реестре зависимостей есть, модуля ещё нет (см. решение 3). Новых Django-приложений кроме зарегистрированного `execution` нет.

## Границы
Входит: запись запуска до вызова runner, идемпотентность по ключу, прямой вызов runner с краткоживущей capability, ожидание до `wait_ms`, опрос и сверка по `execution_id`, отмена, сессии, отказы по полномочиям и поколению, аудит запуска, настройки.

Не входит:
- HTTP API и интерфейс; запуски заданий для проверки работ (`purpose = assessment`, сервисная роль), `has_open_transaction` (WORK-M1A-002, 003)
- квоты на пользователя и любые лимиты сверх runner (OQ-W17)
- хранение полного результата вне БД (нет `storage`), SQLite и Python
- снимки, архивация, `freeze`

## Дополнения к контрактам
Принимаются вместе с паспортом и вносятся в документы до кода. `actor` первым аргументом получает каждая команда и запрос.

| Модуль | Команда или запрос | Кто | Смысл и ошибки |
|---|---|---|---|
| environments | target(environment, expected_generation) | только execution | DTO `EnvTarget(db_name, generation, engine, engine_version)`; владелец среды; чужая и неизвестная дают один `not_found`, статус не `ready` дает `conflict`, чужой номер поколения `version_conflict` |
| execution | run(environment, expected_generation, sql, session, idempotency_key) | владелец среды | уже в контракте; возвращает `ExecutionRef(uuid, status, result)`; `status` accepted или итоговый; `rate_limited`, `version_conflict`, `idempotency_mismatch`, `unavailable`, `not_found`, `conflict` (занятая или закрытая сессия) |
| execution | get(execution) | автор запуска | уже в контракте; для `accepted`, `running`, `unknown` сверка GET с runner; чужой и неизвестный `not_found` |
| execution | cancel(execution) | автор запуска | уже в контракте; фактическое состояние, откат не обещается |
| execution | open_session(environment, expected_generation) / close_session(session) | владелец среды | уже в контракте; `SessionRef(uuid, status)` |

## Решения владельца
Приняты 2026-12-06 как рекомендовано.

1. **Клиент runner без новых библиотек.** Стандартная библиотека (`http.client`), блокирующие вызовы с таймаутами; `requests` и `httpx` в зависимостях нет. Рекомендую так: протокол из шести запросов, повторы запрещены, свойства клиента нужны минимальные
2. **Запрос `environments.target`.** Добавляется в публичный слой `environments` (контракт выше): единственное место, где имя базы покидает модуль. Рекомендую так, альтернатива (имя базы в `EnvironmentRef`) раскрыла бы его всем модулям
3. **Результат и текст SQL хранятся в БД.** Без `storage`: `ExecutionResult.preview` содержит строки в пределах лимитов runner, `ExecutionJob.sql` текст запроса (по модели данных); `stored_object` не создаётся, при появлении `storage` добавляется отдельной миграцией. Текст SQL не попадает в аудит и логи. Рекомендую так
4. **Параметры по умолчанию.** `wait_ms` 2000 (ADR-001), `timeout_ms` 5000, `max_rows` 1000, `max_bytes` 1 000 000, TTL capability 30 с; значения консервативные, не считаются продуктовыми (OQ-W17). Адрес runner `RUNNER_URL`, ключ `RUNNER_CAPABILITY_KEY` из окружения (тот же, что у runner; ключ уже добавлен в `.env`). Принимается ли
5. **Только программный интерфейс модуля.** HTTP API и интерфейс не входят, как и в WORK-M1A-012; запуски для проверки работ, `has_open_transaction` и сервисная роль отложены. Принимается ли
6. **Подпись capability в Django.** Дублируется короткий `sign` (HMAC-SHA256, формат runner); совместимость проверяется тестом против `edu_runner.capability.verify`. Общий пакет не создаётся. Принимается ли

## Правила среза
- Запуск создаётся записью `ExecutionJob(accepted)` и аудитом одной транзакцией до вызова runner; вне транзакции идёт POST; ответ runner обновляет запись условным UPDATE
- Идемпотентность: `unique(actor, idempotency_key)`; тот же ключ и тот же `payload_hash` (среда, поколение, сессия, SQL) возвращает существующий запуск без нового вызова; другой `payload_hash` даёт `idempotency_mismatch`; одновременные запросы создают одну запись и один вызов
- `ExecutionAttempt` одна на запуск: номер 1, повторная отправка никогда не создаётся; обрыв связи после отправки даёт `unknown`, дальше только GET по `execution_id`; ответ 404 или недоступность runner при сверке тоже `unknown`
- 429 runner: запись получает `infra_error` с кодом `rate_limited`, вызывающий получает `rate_limited`; остальные запросы платформы не затронуты
- `expected_generation` обязателен и сверяется с `current_generation` и статусом `ready` в `environments.target`; поколение уходит в runner capability и в запрос
- Capability: audience `runner`, `execution_id` (для сессий `session_id`), `db_name`, `generation`, срок; выпускается на каждый вызов, наружу не отдаётся
- Права `edu_app` по минимуму: `SELECT, INSERT` на сессии и результаты, `UPDATE` только колонок состояния запуска и сессии, DELETE нигде
- Аудит: `execution.run` и `execution.session_opened` с идентификаторами, без SQL, без имён баз

## Разрешённые пути
- `src/modules/execution/`, `src/modules/environments/` (`queries.py`, `contracts.py`), `src/config/` (настройки, INSTALLED_APPS)
- `tests/`: новые тесты; `tests/foundation/test_contracts.py`: execution входит в сверку
- `docs/07-delivery/`, `docs/05-development/environment.md`
- `contracts/runtime-and-files.md`, `data-model/runtime-and-files.md`, `modules/execution.md`, `foreign-keys.yaml`: только дополнения из паспорта
- `docs/06-quality/quality-gates.yaml`: только evidence
- `modules/audit/contracts.py`: только константы типов объектов

Запрещено: менять `AGENTS.md`, `CLAUDE.md`, принятые сценарии, реестры архитектуры и пороги гейтов; трогать `runner/`; ослаблять существующие проверки.

## Порядок срезов
Каждый срез: RED, GREEN, REFACTOR, отдельные коммиты.

| Срез | Содержимое | Сценарии |
|---|---|---|
| 1 | Модели, миграции и grants, `environments.target`, capability, клиент runner, настройки; тесты на настоящем runner и кластере | F-EXE-05, 16, 17 |
| 2 | `run`, `get`, `cancel` в режиме Statement: идемпотентность, сверка, неизвестный исход, 429 | F-EXE-01..04, 06..11, 15 |
| 3 | Сессии: `open_session`, `close_session`, команды в сессии, TTL | F-EXE-12..14 |

## Сценарии
ID `F-EXE-*` действуют только внутри этой задачи. Тип: P позитивный, N негативный, B пограничный, C конкурентный.

| ID | Тип | Given | When | Then | AC |
|---|---|---|---|---|---|
| F-EXE-01 | P | Готовая среда владельца | run, короткий запрос | Итог в ответе, NULL и numeric без искажения, запись и результат сохранены | 007-01 |
| F-EXE-02 | P | Запрос дольше `wait_ms` | run, затем get | `accepted`, затем итог по статусу | 007-02 |
| F-EXE-03 | N | Синтаксическая ошибка | run | `sql_error` с диагностикой СУБД | 007-04 |
| F-EXE-04 | N | Runner недоступен | run | `infra_error`, отличный от `sql_error`; запись создана до вызова; попытка одна | 007-05 |
| F-EXE-05 | N | Чужая, неизвестная, неготовая среда, чужой номер поколения, чужой запуск | run, get, cancel | Один `not_found` для чужого и неизвестного; `conflict` и `version_conflict` для своей | 007-06; 006-07 |
| F-EXE-06 | B | Результат больше лимита | run | Обрезан, `truncated` | 007-08 |
| F-EXE-07 | B | Пустой результат | run | Успех, 0 строк, колонки на месте | 007-09 |
| F-EXE-08 | B | Выполняется запрос | cancel | `cancelled` или фактический исход, откат не обещается | 007-10 |
| F-EXE-09 | B | Связь с runner оборвалась во время UPDATE | run, get | `unknown`, повтора нет, сверка по `execution_id` | 007-11 |
| F-EXE-10 | C | Один ключ, два одновременных запроса | run | Один запуск и один вызов runner | 007-14 |
| F-EXE-11 | N | Тот же ключ, другой SQL | run | `idempotency_mismatch` | 007-15 |
| F-EXE-12 | P | Сессия | BEGIN, изменение, ROLLBACK отдельными run | Одно соединение, изменения отменены | 007-03 |
| F-EXE-13 | C | Сессия | Две команды одновременно | Вторая получает `conflict` | 007-16 |
| F-EXE-14 | B | Сессия простаивает дольше TTL | Следующая команда | Видно, что сессия истекла, транзакция откатилась | 007-12 |
| F-EXE-15 | N | Лимит одновременных запросов runner | run | `rate_limited`, остальное работает | 007-13 |
| F-EXE-16 | N | Любой запуск | Проверка таблиц, аудита, логов, ответов | Нет имён баз, ключа, capability; текста SQL нет в аудите и логах; DELETE у `edu_app` отсутствует | |
| F-EXE-17 | N | Гость или не владелец среды | run, open_session | Отказ как для чужой среды | 007-06 |

## Тесты и RED/GREEN
- pytest и pytest-django на настоящих PostgreSQL платформы и учебном кластере; настоящий runner, запущенный в тесте на `make_server`, и настоящая среда из `PostgresProvisioner`; моков runner и кластера нет, TCP-прокси для обрывов
- Конкурентные сценарии на отдельных соединениях
- Test-first для всех сценариев; для каждого среза сохраняются команда, exit code и причина RED, затем GREEN
- Доказательства: `docs/07-delivery/evidence/WORK-M1A-013/`, без секретов

## Модель угроз и инварианты
- Противник: студент с произвольным SQL, владелец другой среды, повтор и гонка запусков, сбой связи на любом шаге
- Вне модели: суперпользователь кластера, компрометация runner или ключей
- Инварианты: запись запуска существует до вызова runner; один запуск один POST; неизвестный исход не повторяется; имя базы и ключ capability не выходят за модуль; запуск возможен только в текущем поколении готовой среды владельца; текст SQL студента не попадает в аудит и логи

## Stop conditions
- [Общие](../05-development/agent-governance/stop-conditions.md)
- Нужна зависимость или команда контракта сверх названных
- Runner не обеспечивает свойства, на которые опирается контракт

## Ревью и приёмка
- Независимое ревью отдельным агентом по запросу владельца, [чек-лист](../05-development/agent-governance/review-checklist.md)
- Блокируют: повторный POST после неизвестного исхода; запуск в чужой среде или в устаревшем поколении; два запуска на один ключ; имя базы, ключ или SQL в ответе, аудите, логе; DELETE у `edu_app`
- Отчёт по [шаблону](../05-development/agent-governance/completion-template.md)

## Открытые вопросы
Не блокируют срез.
- Числа лимитов и порог ожидания 2 с (OQ-W17, WORK-POC-15)
- Обновление [протокола runner](../02-architecture/contracts/runner.md) (эндпоинты сессий, коды 409, 429, 503, статусы и их коды): ждёт решения владельца
- Правка корневого `pyproject.toml` из WORK-M1A-001 (путь вне паспорта): ждёт подтверждения владельца
