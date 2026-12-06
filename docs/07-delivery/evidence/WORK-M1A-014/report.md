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
- Чтение, рендер Markdown, типы цели `lecture` и `article`, workflow открытия и зависимость `markdown-it-py`: срез 2
- Независимое ревью: по вашему запросу
