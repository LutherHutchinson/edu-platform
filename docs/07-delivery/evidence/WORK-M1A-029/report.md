# WORK-M1A-029, срез 1: модуль storage

2026-12-14, локально: настоящие PostgreSQL 18 и Redis, файлы во временной папке теста.

## Сделано
- приложение `storage`: `start_upload`, `complete_upload`, `cleanup_temporary`, `attachable`, `get_versions`, `download_link`, `open_download`
- миграции и права `edu_app`: версию файла нельзя изменить и удалить
- расписание `storage.cleanup` раз в час
- `FILES_ROOT`, `FILES_MAX_MB`; WORK-CR-014 про файлы на диске

Отличия контракта от прежнего: `complete_upload` получает содержимое, `download_link` отдаёт подписанный токен, добавлены `attachable`, `get_versions`, `open_download`. Загружать может только `content` с MFA.

## Проверки
RED: тесты не собирались, модуля не было.

GREEN: `storage`, `foundation` проходят (193), `knowledge` прошёл до переноса теста гонки. `ruff`, `check_arch.py`, `check_docs.py`, `makemigrations --check` чистые.

## Не проверено
- полный набор тестов и CI, push не делался
- задача `storage.cleanup` в настоящем воркере
- независимое ревью

## Не в этом срезе
Вложения лекций (срез 2) и страницы (срез 3): пользователю модуль пока не виден. Аудит несовпадения суммы запишет вызывающий модуль.
