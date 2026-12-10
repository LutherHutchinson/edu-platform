# WORK-M1A-023 — отчёт

## Срез 1: поля, миграция, права, запросы

Требования: WORK-CR-007, AC-004-02, 03, 05.

- `ReferenceArticle.subject` и `topic`, миграции `knowledge` 0005 (поля с `db_default`) и 0006 (UPDATE этих колонок для `edu_app`)
- `load_article` принимает необязательные `subject`, `topic`; без них прежние значения сохраняются; оба пишутся в аудит
- `article_cards()`: название, предмет, тема, первый абзац и первый блок кода

RED: `tests/modules/knowledge/test_topics.py` 18 failed (нет параметров и запроса). GREEN: `pytest tests/modules/knowledge tests/foundation tests/workflows` 345 passed; ruff, `check_arch`, `check_docs`, `makemigrations --check` зелёные. Миграции на локальном PostgreSQL применены, откачены до 0004 и применены снова.

В `tests/knowledge_support.py` помощник `new_article` теперь передаёт дополнительные аргументы в `load_article`.

Не проверено: параллельная загрузка одной статьи с разными темами отдельным тестом (строка статьи берётся под `select_for_update`).
