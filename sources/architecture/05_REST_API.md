# Спецификация REST API
Статус: проект v0.1 для согласования. Основание: Техническое задание и брифы разработчика и дизайнера, редакции Django. Все новые идентификаторы, схемы, сроки и технические контракты ниже — проектные решения, а не утверждённые нормы. При конфликте действует согласованное ТЗ.

## Общий контракт
Префикс /api/v1, JSON UTF-8, UUID, ISO 8601 UTC, decimal баллы строкой. Same-origin session cookie, CSRF для POST/PATCH/DELETE; 401 при отсутствии аутентификации (настроить DRF), 403 при запрете, 404 для скрытого объекта, 409 конфликт состояния/версии, 422 бизнес-валидация (явный exception handler), 429 квота/частота, 503 временная недоступность. Ошибка: {"code":"TOPIC_TAKEN","message":"Тема занята","field_errors":{},"correlation_id":"uuid"}. Списки: {"results":[],"next":null,"previous":null}; cursor pagination для истории, limit до 100 (предложение). Изменяющие длительные операции принимают Idempotency-Key, уникальный по actor/action; повтор с иным payload — 409. 202 возвращает operation_id и status_url; GET operations/{id} → QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED, progress nullable, result/error. Авторизация каждого запроса по RBAC. OpenAPI генерируется drf-spectacular, TS клиент в CI; данный документ — проект контрактов, не валидированная полная OpenAPI-схема.
## Каталог операций (пути относительно /api/v1/)
| Метод и путь | Вход → результат |
|---|---|
| POST auth/register | email,password → 201 |
| POST auth/verify-email | token → 204 |
| POST auth/login | email,password → session или mfa_required |
| POST auth/mfa | challenge,code → session |
| POST auth/logout | → 204 |
| POST auth/password-reset | email → 202 нейтральный ответ |
| POST auth/password-reset/confirm | token,password → 204 |
| GET me; GET me/sessions | профиль, роли, сессии |
| DELETE me/sessions/{id} | → 204 |
| POST enrollments/redeem | code → enrollment |
| GET courses; GET courses/{id}/plan | доступные курсы, названия/статусы |
| GET assignments/{id}/content | разрешённая версия, без скрытых тестов |
| PATCH groups/{id}/access/{assignment_id} | opens_at,due_at,suspended → access |
| POST groups/{id}/invitations | expires_at,max_uses → code один раз |
| DELETE invitations/{id} | → 204 |
| GET groups/{id}/enrollments | scope roster |
| POST enrollments/{id}/transfer | group_id,reason → enrollment |
| GET practice | topic,difficulty,status,q → список |
| POST assignments/{id}/attempts | → attempt, workspace, pinned version |
| GET workspaces/{id}/schema | таблицы, поля, ключи, связи |
| GET/POST workspaces/{id}/scripts | список / name,content → script |
| PATCH scripts/{id} | content,revision → новая ревизия |
| POST workspaces/{id}/executions | kind,code,session_id? → 202 |
| GET executions/{id} | state, duration, error, result metadata |
| GET executions/{id}/rows | cursor,limit → columns,rows,truncated |
| POST executions/{id}/cancel | → 202 |
| POST workspaces/{id}/reset | confirm,generation → 202 |
| GET courses/{id}/topics | свободные места |
| POST projects | topic_slot_id → 202 |
| GET projects/{id} | тема, workspace, этапы, прогресс |
| GET/POST workspaces/{id}/checkpoints | список / reason → 202 |
| POST workspaces/{id}/restore | checkpoint_id,generation,confirm → 202 |
| POST transfers/preview | source,target,objects → plan,conflicts |
| POST transfers/{id}/apply | confirm → 202 |
| POST workspaces/{id}/files | multipart → file metadata |
| GET files/{id}/download | проверенная краткоживущая ссылка |
| POST attempts/{id}/submit | generation,confirm → 202 |
| GET submissions/{id} | manifest, review status, grade, closure |
| GET reviews | group_id,state → очередь |
| POST submissions/{id}/review-workspace | → 202 |
| POST submissions/{id}/expert-review | criteria[],remarks[] → review |
| POST submissions/{id}/grade-corrections | points,reason → grade revision |
| POST remarks/{id}/verify | evidence → 202 или экспертная проверка |
| GET courses/{id}/results | свои оценки/компетенции/место |
| GET groups/{id}/analytics | scope агрегаты и детализация staff |
| GET groups/{id}/rating | staff полный рейтинг |
| GET/POST ai/requests | история / context,kind,question? → 202 |
| GET ai/quota | consumed,reserved,limit,reset_at |
| GET knowledge/articles | q → статьи |
| GET/POST me/bookmarks; GET/POST me/notes | приватные объекты |
| GET notifications; PATCH notifications/{id} | список / read=true |
| POST announcements | audience,title,body,publish_at,expires_at |
| PATCH groups/{id}/attestation | разрешённые параметры и версия |
| POST exams/{id}/attempts | допуск, вариант, deadline → attempt |
| POST exam-attempts/{id}/submit | ответы, workspace snapshot → 202 |
| POST exams/{id}/retakes | enrollment_id,reason → разрешение |
| GET groups/{id}/exports | format=xlsx/csv → 202 |
| GET operations/{id} | статус и результат |

## Примеры ключевых контрактов
POST workspaces/{id}/executions: {"kind":"SQL","code":"SELECT 1","session_id":null}. Ответ 202: {"operation_id":"uuid","execution_id":"uuid","status_url":"/api/v1/operations/uuid"}. Результат: columns [{name,type}], rows [[1]], truncated:false; NULL передавать JSON null, numeric точной строкой. Не возвращать credentials, stack trace, скрытые тесты.
POST attempts/{id}/submit: {"generation":7,"confirm":true}. 409 при уже принятой сдаче или устаревшей версии; повтор того же ключа возвращает исходную операцию. Сбой снимка не расходует попытку. GET submission: assessment_state, closure_state, confirmed_points, max_points, mandatory_open_count, content_version_id, submitted_at. Отдельные поля, не один общий статус.
POST ai/requests: {"context_id":"uuid","kind":"HINT"}; уровень рассчитывает сервер, клиент не передаёт желаемый уровень. Для QUESTION — question и optional selection. 429 QUOTA_EXHAUSTED с reset_at; 403 HELP_DISABLED. Повторный ключ не расходует квоту дважды.
## Нерешённые контракты
Полные JSON Schema всех DTO, точные правила пагинации и фильтров, API администрирования/прокторинга, политика загрузки файлов, TOTP enrollment, изменение email и лимиты runner должны быть детализированы до реализации соответствующего модуля. Версионирование: добавления совместимы, breaking change — новый major; CI проверяет schema diff.
