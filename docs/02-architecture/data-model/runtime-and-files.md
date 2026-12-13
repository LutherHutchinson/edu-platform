# Среды, исполнение и файлы

## environments
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| EnvironmentTemplate | engine, engine_version, init_script, checksum | неизменяем | AC-006-01 |
| Workspace | owner, offering_uuid, kind, scope_uuid | unique owner, offering, kind, scope; kind: practice, sandbox, check; scope: задание или серия, для check запуск проверки, для sandbox пусто (уникальность через nulls not distinct) | AC-006-02, 10 |
| Environment | workspace, template, profile, current_generation, status, last_activity_at | одна на workspace; status: provisioning, ready, resetting, archiving, archived, failed | AC-006-08, 13, 17 |
| EnvironmentGeneration | environment, number, db_name, db_role, origin, restored_from, archive | unique environment и number; db_name уникален и случаен; origin: template, snapshot, archive; snapshot только с restored_from | AC-006-03, 07, 11, 14, 16 |
| Snapshot | environment, generation, db_name, status, size, token | db_name уникален и случаен (snap_ и 16 hex); status: preparing, ready, failed, abandoned; ready только с size; один не-failed снимок на environment и token; строка создаётся до копирования; изменяются только status, size | AC-009-01, 09, 12 |

`EnvironmentTemplate.init_script` в M1a-012 хранится текстом до появления `storage` (WORK-M1A-012, решение 1); поле заменяется ссылкой на FileVersion отдельной миграцией.

Среда kind check создаётся из снимка отправки на время проверки и студенту не видна.

Операция с номером поколения, отличным от текущего, отклоняется (fencing). Очистка по неактивности переводит среду в archiving условным обновлением по version; для серии база удаляется только после записи archive (AC-006-15).

Текст SQL песочницы хранится файлом в storage с владельцем-студентом и не зависит от жизни базы. EditingLease в M1a не создаётся: хватает OCC.

## execution
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| SQLSession | generation, actor, status, expires_at, runner_ref | status: open, closed, expired, lost; не больше одной исполняющейся команды | AC-007-03, 12, 16 |
| ExecutionJob | generation, actor, session, purpose, sql, idempotency_key, payload_hash, status | unique actor и idempotency_key; purpose: interactive, assessment; status: accepted, running, succeeded, sql_error, infra_error, cancelled, unknown | AC-007-04, 05, 11, 14, 15 |
| ExecutionAttempt | job, number, runner_ref, started_at, finished_at | unique job и number; повтор интерактивной мутации не создаётся | AC-007-11 |
| ExecutionResult | job, columns, row_count, truncated, preview, stored_object, error_code, error_message | один на job; numeric хранится строкой | AC-007-01, 08, 09 |

KernelSession, KernelGeneration и CellExecution относятся к M1b и M2.

В M1a-013 `runner_ref` не заводится: uuid запуска и сессии и есть ссылка на runner. `stored_object` у ExecutionResult появится вместе с storage; до этого результат хранится в `preview`.

## storage
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| StoredObject | bucket, key, size, sha256, status | key уникален и не строится из имени пользователя; status: quarantine, available, rejected | AC-012-01, 04, 05, 06 |
| UploadSession | owner, declared_name, declared_size, status, expires_at, file_version | status: open, completed, expired; завершается один раз | AC-012-08, 10 |
| File | owner, name | | |
| FileVersion | file, number, stored_object | неизменяема; unique file и number | AC-012-11 |
| ArtifactManifest | purpose, status, sealed_at, checksum | status: open, sealed; после sealed не меняется | AC-009-09, 16 |
| ManifestEntry | manifest, path, stored_object, sha256 | unique manifest и path; неизменяема после sealed | AC-012-09 |

FileCollection и RetentionPolicy в M1a не создаются. Объект из sealed-манифеста не удаляется очисткой.

## operations
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| Operation | kind, actor, idempotency_key, payload_hash, status, attempts, heartbeat_at, result_ref | unique actor, kind, idempotency_key; status: queued, running, succeeded, failed, unknown, cancelled | AC-009-11, 16 |
| OutboxMessage | event_id, type, payload, published_at, delivered_at, attempts | пишется в транзакции изменения; event_id уникален; delivered_at ставит потребитель после всех подписчиков, без неё отправленное давно событие уходит снова, пока attempts (запуски потребителя) меньше 30 | AC-009-03 |
| InboxMessage | consumer, event_id, processed_at | unique consumer и event_id | AC-010-13 |

## audit
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| AuditEvent | actor_uuid, action, object_type, object_uuid, reason, data, occurred_at | только добавление; без паролей, токенов и текста решений | AC-001-17; AC-002-01; AC-003-02 |
