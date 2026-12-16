# WORK-M1B-002, срез 4: задания и оценивание SQLite

Статус: реализовано, проверено на контейнерах Compose, независимое ревью пройдено, находки исправлены. Стоит на ветке среза 3b (`feature/m1b-002-grading`).

## Объём
- `modules/execution/routing.py`: проверочная копия SQLite (`kind == check`) направляется в `runner-sqlite`.
- `modules/environments/provisioner.py`, `commands.py`, `maintenance.py`: `for_kind(CHECK, SQLITE, n)` возвращает кластер SQLite, `check_copy` для снимка SQLite готов без ожидания кластера PostgreSQL, `maintenance.cleanup` закрывает и удаляет брошенные проверочные копии.
- `runner/edu_runner/sqlite/executor.py`: проверочные запуски без `max_db_bytes` получают потолок `RUNNER_MAX_DB_BYTES` (`self._ceilings["max_db_bytes"]`), не обходя его и не урезаясь до дефолта 50 МБ.
- `modules/assignments`: `GradingTerms` несёт `engine` и `engine_version`, закреплённые за отправкой.
- `modules/assessment`: `ResultRef` отдаёт `failure_kind` последнего запуска; `comparison.matches` поддерживает безтиповые столбцы SQLite (`type == ""`) для дробных чисел (`REAL`), целых, текстовых кодов с ведущими нулями и объявленных `column_types` (`numeric`, `text`) по классам хранения ячеек.
- `workflows/assessment.py`, `practice.py`, `review.py`, `templating.py`, `views.py` и шаблоны: сверка пары отправки с `ENGINE_VERSIONS` и обработка `engine_mismatch` от runner с откладыванием проверки без оценки (`engine_version_mismatch`), вывод причины студенту и преподавателю без раскрытия внутреннего кода, выбор СУБД при создании шаблона базы и скрытие элементов управления сессией на странице практики SQLite.
- Обновлён контракт `docs/02-architecture/contracts/assignments-and-grades.md`.

Не входит: песочница (срез 5), режим сессии SQLite, автоматическая перепроверка после смены версии без решения преподавателя.

## Модель угроз
| Угроза | Мера |
|---|---|
| отправка SQLite оценивается в PostgreSQL или наоборот | пара берётся из неизменяемой отправки, копия с другой парой закрывается без запросов; подмена движка при публикации версии задания отклоняется |
| образ runner обновился, версия SQLite сменилась | несовпадение с `ENGINE_VERSIONS` или отказ `409 engine_mismatch` от runner даёт `technical_failure` (`engine_version_mismatch`) без оценки; причина видна студенту и преподавателю |
| SQLite-проверка трогает кластер проверок PostgreSQL | ни `workflows/assessment.py`, ни `environments.check_copy` для SQLite не обращаются к `CHECK_DB` |
| проверочный запрос меняет файл студента или обходит `RUNNER_MAX_DB_BYTES` | копия — отдельный файл `env_<hex>/g1.db` из снимка; запрос без `max_db_bytes` зажат потолком `RUNNER_MAX_DB_BYTES` |
| утечка файлов проверочных копий на томе `runner-sqlite` при гибели воркера | `maintenance.cleanup` архивирует и ставит на удаление незакрытые среды `check` старше срока удержания |

## Критерии
| # | Критерий |
|---|---|
| G1 | `resolve(check, sqlite, версия)` ведёт в `runner-sqlite`; чужая версия, не строка и неизвестный вид отклоняются |
| G2 | `for_kind(check, sqlite, n)` даёт кластер с целым номером поколения (`bool` и пустое значение отклоняются) |
| G3 | несовпадение версии отправки с `ENGINE_VERSIONS` или отказ `engine_mismatch` от runner откладывает проверку без оценки (`engine_version_mismatch`) |
| G4 | SQLite-проверка и `environments.check_copy` не ждут кластер проверок PostgreSQL; PostgreSQL-проверка идёт прежним путём |
| G5 | копия другого движка, чем у отправки, не опрашивается и закрывается |
| G6 | версия проверяется раньше снимка, лимит повторных доставок — раньше версии |
| G7 | `GradingTerms` несёт пару `(engine, engine_version)`, закреплённую за отправкой |
| G8 | проверочная копия снимка SQLite создаётся отдельным файлом, правка копии не меняет файл студента, копия сносится службой и фоновой уборкой |
| G9 | `comparison.matches` в SQLite корректно сравнивает `INTEGER`, `REAL`, текстовые коды с ведущими нулями и проверяет `column_types` (`numeric`, `text`) по ячейкам |
| G10 | причина `engine_version_mismatch` показывается студенту и преподавателю понятным текстом без внутреннего кода и подавляется у студента после ручной оценки |
| G11 | автор создаёт шаблон SQLite через веб-форму, а страница практики SQLite не показывает управление сессией |

## Результат и доказательства
Тесты среза и ревью:
- `tests/workflows/test_assessment_sqlite.py` (сквозное оценивание SQLite через живой контейнер `runner-sqlite` с `REAL` и `column_types`, отложенная проверка при смене версии, запрет подмены движка при публикации версии задания, скрытие сессий в практике)
- `tests/workflows/test_assessment_engines.py` (G3–G6, G10)
- `tests/modules/assessment/test_comparison.py`, `test_results.py` (G9, `ResultRef.failure_kind`)
- `tests/runner_sqlite/test_sqlite_review4.py` (потолок `max_db_bytes` для проверочных запусков)
- `tests/modules/execution/test_engine_routing.py` (G1)
- `tests/modules/environments/test_engine_cluster.py`, `test_sqlite_environments.py` (G2, G4, G8)
- `tests/modules/assignments/test_grading_terms.py` (G7)
- `tests/workflows/test_student_practice_submit.py`, `test_teacher_submission.py`, `test_template_pages.py` (G10, G11)

Прогоны на реальных контейнерах Docker Compose (`db`, `learning-db`, `check-db`, `runner`, `check-runner`, `runner-sqlite`, шлюзы и `redis`):
- RED подтверждён до реализации на базовых сценариях (13 падений), на выводе причины сбоя (10 падений) и на всех находках ревью (13 падений).
- GREEN:
  - набор среза 4, `runner_sqlite` и ревью: `578 passed, 3 skipped` (3 Linux-only теста адаптера на macOS);
  - `tests/modules/assessment`: `282 passed`;
  - широкий прогон `workflows` assessment/check + `modules/assignments` + `modules/execution` + `modules/environments`: `811 passed` (`801` + `10` после перезапуска без правок на лету).
- Статические и контрактные проверки: `ruff check .`, `ruff format --check .`, `manage.py makemigrations --check --dry-run`, `tools/check_arch.py`, `tools/check_docs.py` — все зелёные.

## Независимое ревью
| Находка | Исправление |
|---|---|
| `comparison.matches` на столбцах SQLite (`type == ""`) ломал дробные числа (`REAL`) и `column_types` | безтиповые столбцы SQLite используют числовое сравнение без потери ведущих нулей, а при `column_types` проверяют класс хранения ячейки (`int\|float` для `numeric`, `str` для `text`) |
| запуск `check` без `max_db_bytes` обходил `RUNNER_MAX_DB_BYTES` и резал квоту > 50 МБ дефолтом | `SqliteExecutor.start` подставляет `ceilings["max_db_bytes"]`, когда запрос не передал `max_db_bytes` |
| осиротевшие проверочные копии `kind == check` не убирались фоновой задачей | `maintenance.cleanup` архивирует и ставит на удаление старые незакрытые среды `check` |
| текст `failure_note` противоречил уже выставленной оценке и обещал автоперепроверку; у студента при `manual` оставался флаг `check_failed` | текст уточнён («Автоматическая проверка отложена... Решение принимает преподаватель»), при `manual` у студента `check_failed=False` и `failure_note=""` |
| форма создания шаблона создавала только PostgreSQL, а практика SQLite показывала кнопку сессии | в `template_form.html` и `templating.create` добавлен выбор СУБД; блок сессии скрыт при `engine != postgresql` |
| `environments.check_copy` для снимка SQLite обращался к PostgreSQL `check_cluster` | для `SQLITE` контекст-менеджер сразу возвращает `True` |
| отказ `409 engine_mismatch` от runner записывался как `runner_unavailable` | `_query` и `_check_in_copy` переводят `engine_mismatch` в `engine_version_mismatch` |
| `for_kind` принимал `bool` как `int`; контракт `assignments-and-grades.md` не отражал новые поля | проверка `type(number) is not int`; контракт и отчёт обновлены |

## Не проверено и остаточные риски
- Linux-специфичные проверки `RLIMIT_*` внутри хостового pytest пропускаются на macOS (`3 skipped`), но сквозной прогон шёл через Linux-контейнер `runner-sqlite`.
- Нагрузочные измерения параллельного оценивания SQLite отложены до серверного стенда (согласно паспорту WORK-M1B-002).
