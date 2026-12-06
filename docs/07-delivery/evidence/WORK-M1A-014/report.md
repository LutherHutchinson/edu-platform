# WORK-M1A-014 — отчёт

## Срез 1: загрузка лекций и статей
Изменено: новое приложение `src/modules/knowledge/` (модели `Lecture`, `LectureVersion`, `ReferenceArticle`, `ReferenceArticleVersion`, `load_lecture`, `load_article`, миграции 0001 и 0002 с grants), константы `LECTURE` и `ARTICLE` в аудите, `INSTALLED_APPS`, зависимость `audit` у `knowledge` (`module-registry.yaml`, `dependencies.yaml`, `modules/knowledge.md`, `diagrams.md`), контракты (`load_lecture`, `load_article` вместо `load_material`), `tests/foundation/test_contracts.py` (модуль knowledge, `get_*` отложены), очистка таблиц в `tests/conftest.py`, тесты `tests/modules/knowledge/`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/knowledge` | ModuleNotFoundError: нет `modules.knowledge` |
| GREEN | `pytest tests/modules/knowledge tests/foundation tests/tools` | 190 passed |
| Полный набор | `pytest tests` | 1406 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-KNW-01..08 (первая и следующая версии лекции и статьи, одинаковый текст даёт новую версию, один slug в разных курсах, роли и MFA, невалидный ввод включая checksum, суррогаты, лимит, вложения, лимит ровно и эмодзи, гонка двух загрузок и двух первых загрузок, права `edu_app`, сбой аудита).

## Решения и отклонения
- `dependencies.yaml` и `diagrams.md` тоже получили зависимость `audit`: `check_arch` и `check_docs` сверяют их с реестром, поэтому правка из решения 4 затрагивает эти файлы
- Строка о `get_lecture(slug)` в контракте остаётся до среза 2, где она заменяется чтением по `uuid`
- Первая загрузка создаёт строку лекции во вложенной транзакции и повторяет поиск при `IntegrityError`; строка блокируется `FOR UPDATE`

## Не сделано и риски
- Чтение, рендер, workflow и зависимость: срез 2 (ниже)
- Независимое ревью: по вашему запросу

## Срез 2: чтение, рендер и открытие
Изменено: `src/modules/knowledge/{queries,render,contracts}.py` (`get_lecture`, `get_article`, `MaterialView`), `src/workflows/materials.py` (`open_lecture`, `open_article`), типы цели `lecture` и `article` в `courses/access.py`, зависимость `markdown-it-py` (`pyproject.toml`, `uv.lock`), контракты и workflows, `tests/foundation/test_contracts.py` (отложенных чтений нет), тесты `test_read.py`, `tests/workflows/test_materials.py`, помощник `tests/html_support.py`.

| Этап | Команда | Результат |
|---|---|---|
| RED | `pytest tests/modules/knowledge/test_read.py tests/workflows/test_materials.py` | ImportError: нет `knowledge.queries` и `workflows.materials` |
| GREEN | `pytest tests/modules/knowledge tests/workflows tests/foundation` | зелёные |
| Полный набор | `pytest tests` | 1441 passed; ruff, `check_arch`, `check_docs` зелёные |

Сценарии: F-KNW-09..16 (чтение лекции и статьи, текущая версия, 22 враждебных входа с проверкой вывода по белому списку тегов, атрибутов и схем ссылок, обычный Markdown с таблицей и кодом, картинки как текст, чтение без записей, неизвестные и кривые идентификаторы, зачисленный студент, единый not_found при любом отказе доступа, лекция чужого курса, преподаватель без зачисления).

## Решения и отклонения
- `MaterialView` получил `course_uuid`: workflow сверяет курс лекции с курсом потока (`course_of`), иначе правило доступности на чужую лекцию открыло бы её
- Допустимые схемы ссылок: http, https, mailto и относительные; у блоков кода остаётся атрибут `class` (язык), он не исполняется
- Существующий тест `test_naive_time_and_unknown_target_are_rejected` использовал `lecture` как неизвестный тип цели; заменён на `video`, проверка не ослаблена

## Не сделано и риски
- `get_*` сам не проверяет зачисление: страницы обязаны ходить через workflow
- Вложения: после появления `storage`
- Независимое ревью: по вашему запросу
