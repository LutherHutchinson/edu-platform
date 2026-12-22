# Среды, исполнение, файлы и служебные модули

## environments
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| ensure(owner, offering, kind, scope, template) | модули | одна Workspace и Environment на ключ; provisioning асинхронный | conflict, unavailable | AC-006-01, 02, 08, 10, 12 |
| open_sandbox(offering, engine) | студент через workflow | песочница владельца на выбранной СУБД; шаблон и версию выбирает сервер, повтор возвращает ту же среду; доступ к курсу проверяет workflow | validation, unavailable | WORK-FR-027 |
| find_sandbox(offering, engine) | студент через workflow | своя песочница выбранной СУБД или пусто; ничего не создаёт и не отмечает активность | forbidden | WORK-FR-027 |
| open_project_environment(offering, project, engine) | владелец проекта через модуль projects | постоянная среда проекта на закреплённом PostgreSQL; шаблон и версию выбирает сервер, подмена движка отклоняется и пишется в аудит, повтор возвращает ту же среду; сброс разрешён только после сбоя создания, автоархивации нет; принадлежность проекта и зачисление проверяет вызывающий, поэтому вызывать только из модуля projects | forbidden, validation | WORK-FR-011 |
| find_project(project) | владелец проекта | своя среда проекта или пусто; ничего не создаёт и не отмечает активность | forbidden | WORK-FR-011 |
| restore_project(environment, snapshot) | владелец среды проекта через модуль projects | новое поколение из готового снимка этой среды; наличие базы снимка и её контрольная сумма проверяются до переключения, иначе snapshot_damaged; прежнее поколение удаляется, когда новое стало ready; из ready и failed, не замороженной | forbidden, validation, not_found, conflict, busy, snapshot_damaged, unavailable | WORK-FR-011 |
| reset(environment, expected_generation, source) | владелец через workflow | новое поколение, старое отсекается; source: шаблон или снимок последней отправки серии, выбирает workflow | version_conflict, conflict | AC-006-03, 07, 11, 16 |
| get_template(template) | роль content с MFA, admin с MFA | движок и версия шаблона, без init_script | forbidden, not_found | AC-010-11 |
| create_template(title, engine, init_script) | content с MFA | новый неизменяемый шаблон, версию движка задаёт платформа, проверка ставится в очередь; повтор с тем же движком и скриптом возвращает тот же шаблон; аудит; TemplateRef | forbidden, validation | AC-004-05 |
| check_template(template) | content с MFA | повторный запуск неудачной или не выполнявшейся проверки; идущую и успешную не трогает | forbidden, not_found | |
| list_templates() | content с MFA, admin с MFA | TemplateItem: uuid, название, движок, версия, дата, состояние проверки, текст ошибки и строка скрипта; без init_script | forbidden | |
| catalog(environment) | владелец | TableRef(name, columns) таблиц, видимых роли среды, на момент создания базы текущего поколения, вне схемы public с именем схемы; читается один раз, пусто, пока не прочитан или при сбое чтения | not_found | |
| get(environment) | владелец, преподаватель области на чтение | состояние и generation; среды kind check видны службе проверки и преподавателю-владельцу, студенту нет | | AC-006-06; AC-010-05 |
| freeze(environment, expected_generation, token) | workflow отправки | запрет входа на время снимка; токен задаёт вызывающий, повтор с ним безопасен; FreezeRef(token, generation) | conflict, version_conflict, unavailable | AC-009-15 |
| unfreeze(environment, token) | workflow отправки | снимает только свою заморозку; чужой токен ничего не меняет; живую недостроенную копию не убирает, пока не истекут её таймауты | unavailable, busy | AC-009-15 |
| snapshot(environment, token) | workflow отправки | под токеном своей заморозки; SnapshotRef(uuid, generation, size, environment, checksum): копия базы под ролью-держателем без входа, готова целиком или не создана; checksum есть у снимков проекта, если подсчёт уложился в `SNAPSHOT_CHECKSUM_S`; busy, если копию строит другой процесс | conflict, busy, validation, unavailable | AC-009-01, 09, 12, 15 |
| begin_snapshot(environment, token) | workflow отправки | то же, но операцией `environments.snapshot` с тремя доставками; результат операции: uuid снимка; после последней неудачной доставки среда размораживается | conflict, validation | AC-009-09, 12 |
| snapshot_ref(snapshot) | владелец | SnapshotRef готового снимка без имени базы, с uuid среды, в которой он снят | not_found | AC-009-01 |
| check_copy(snapshot) | workflow проверки: те же, что у create_check_copy | пока открыт блок, копия кластера проверок не подменяется; true, если копия начата позже готовности снимка, иначе просит новую | not_found | AC-010-09 |
| create_check_copy(snapshot, run) | workflow проверки: владелец снимка или преподаватель с MFA | временная среда kind check из готового снимка; повтор с тем же run возвращает ту же среду | not_found, validation | AC-010-01, 05 |
| drop_check_copy(environment) | только служба проверки от имени владельца копии | закрывает среду kind check (статус archived) и операцией `environments.drop` удаляет базу текущего поколения; повтор безопасен; недостроенная копия после закрытия не открывается | not_found | AC-010-05 |
| archive_idle(environment, expected_version, snapshot) | планировщик | готовая незамороженная база без активности дольше `ENVIRONMENT_IDLE_DAYS` получает статус archived и удаляется операцией `environments.drop`; с snapshot (готовый снимок этой же среды) восстановление идёт из него, без него из шаблона; что можно удалять, решает workflow | forbidden, not_found, conflict, version_conflict | AC-006-13, 14, 17 |
| saved_state(environment, snapshot) | планировщик | SavedState(generation, since, size), если снимок описывает текущее поколение, пока в нём ничего не запускали после since; иначе пусто | forbidden | AC-006-14, 15 |
| idle() | планировщик | (uuid, version) сред практики, которые пора очистить | forbidden | AC-006-13 |
| resume(environment) | владелец | отмечает активность; архивную среду пересоздаёт новым поколением из сохранённого снимка или шаблона | not_found | AC-006-13 |
| recreated(environment) | владелец | true, если текущее поколение создано вместо очищенного | not_found | AC-006-13 |
| target(environment, expected_generation) | execution | EnvTarget: имя базы, номер поколения, движок; только для запуска SQL | not_found, conflict, version_conflict | AC-007-01, 06; AC-006-07 |
| has_open_transaction(environment, expected_generation) | владелец | true, если у роли среды есть незавершённая транзакция, по pg_stat_activity учебного кластера | not_found, version_conflict, unavailable | AC-009-22 |
| generation_target(generation) | execution | EnvTarget любого поколения своей среды, в том числе отсечённого; для сверки начатых запусков | not_found | AC-007-11 |

В M1a-012 действуют `ensure`, `reset` (source только `template`) и `get` для владельца среды, в M1a-013 добавлены `target` и `generation_target`, в M1a-015 `freeze`, `unfreeze`, `snapshot`, `snapshot_ref`, `check_copy` и `create_check_copy`, а `reset` принимает источник `snapshot`; прочие строки раздела появляются в задачах снимков и архивации. Среда не `ready`, пока провижининг не закончен; `reset` меняет `current_generation` сразу, старое поколение отсекается. Пароль роли среды не хранится, он вычисляется HMAC от `db_name` ключом `LEARNING_ROLE_KEY`.

Проверка шаблона идёт операцией `environments.check_template` (ключ `check_template:<uuid шаблона>:<номер запуска>`, `retry_safe`): под ролью среды в учебном кластере строится временная база и сразу удаляется. Ошибка скрипта записывается в результат проверки (сообщение, строка) и не повторяется; пробная сборка прерывается по общему лимиту 60 с, это тоже ошибка скрипта; сбой кластера повторяется и после третьей попытки даёт failed без текста ошибки кластера. Шаблон, после которого база больше квоты учебной базы, проверку не проходит. Квоту во время работы проверяет runner (см. [runner](runner.md)), отдельного запроса у environments нет.

Операция `environments.snapshot` (ключ `snapshot:<uuid среды>:<токен>`, `retry_safe`) делает снимок под токеном заморозки; сверка находит готовый снимок токена. Брошенные недостроенные копии убирает `maintenance.cleanup`, заморозки старше срока без недостроенной копии размораживает `maintenance.recover`; beat запускает их задачами `environments.recover` (раз в минуту) и `environments.cleanup` (раз в 10 минут).

Провижининг и удаление баз идут операциями `environments.provision` (ключ `provision:<uuid поколения>`) и `environments.drop` (ключ `drop:<uuid поколения>`), обе `retry_safe`; после трёх неудачных попыток среда получает failed и ждёт сброса. `OperationRef` содержит `key`, по нему обработчик находит поколение; имя базы в ключи, логи и таблицу операций не попадает. Отметка готовности стоит на роли среды (`COMMENT ON ROLE`), а не на базе: владелец базы её не меняет. Реестры доступны модулям через `modules.operations.commands.register` и `subscribe`.

Базы и роли создаёт порт Provisioner в worker с отдельной учётной записью кластера: create, run_template, set_readonly, dump, restore, drop. Роль студента не получает CREATEDB, CREATEROLE, доступ к чужим базам и файлам сервера (AC-006-04, 05).

## execution
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| run(environment, expected_generation, sql, session, idempotency_key) | владелец через workflow, сервисная роль проверки (назначение `assessment` только над средой вида `check`) | ExecutionDTO: готовый результат или accepted | rate_limited, version_conflict, idempotency_mismatch, unavailable | AC-007-01, 02, 04, 05, 08, 09, 11, 13, 14, 15; AC-006-07 |
| ran_since(generation, moment) | планировщик | был ли в поколении запуск после moment, без moment любой | forbidden | AC-006-15 |
| key_is_used(idempotency_key) | workflow перед запуском после срока | да или нет: был ли уже запуск с этим ключом | | WORK-CR-010 |
| get(execution) | автор запуска | статус и результат; при unknown сверка с runner | | AC-007-02, 06, 11 |
| cancel(execution) | автор запуска | cancelled или фактический исход | conflict | AC-007-10 |
| open_session(environment, expected_generation) | владелец | SessionRef: SQLSession с TTL | version_conflict, rate_limited, unavailable | AC-007-03, 12, 16 |
| current_session(environment, expected_generation) | владелец | SessionRef ещё не истёкшей сессии в этом поколении или пусто | version_conflict, conflict | AC-007-03 |
| has_runs(environment, expected_generation) | владелец | да или нет: были ли его запуски в этом поколении | version_conflict, conflict | AC-006-13 |
| close_session(session) | владелец | откат транзакции, итоговый статус сессии | conflict, unavailable | AC-007-03, 12 |

Статусы sql_error и infra_error различаются всегда. Ошибка самого сервера (SQLSTATE классов 53, кроме 53400, 58 и XX) это infra_error; ошибка из RAISE это sql_error при любом коде. Повторная отправка в runner не выполняется ни для какого статуса.

## storage
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| start_upload(name, size) | роль content с MFA | UploadSession на час | forbidden, validation | AC-012-06 |
| complete_upload(upload, content) | владелец | сверка размера и начала файла, SHA-256, неизменяемая FileVersion; повтор возвращает ту же | not_found, validation | AC-012-01, 05, 08, 10 |
| create_manifest / add_entry / seal | модули | принимаются только доступные и разрешённые объекты | conflict, checksum_mismatch | AC-012-03, 04, 05, 09, 11; AC-009-16 |
| attachable(versions) | загрузивший файлы | FileRef своих версий, суммы сверены с диском | not_found, checksum_mismatch | AC-012-03, 04 |
| get_versions(versions) | модули | FileRef по списку, без содержимого | not_found | AC-003-04 |
| download_link(version) | модуль-владелец после проверки прав | подписанный токен этому пользователю на 5 минут | not_found, forbidden | AC-012-02, 07 |
| open_download(token) | тот же пользователь | FileRef и содержимое, сумма сверяется | not_found, checksum_mismatch | AC-012-03, 04, 07 |
| cleanup_temporary() | планировщик | удаляет просроченные незавершённые загрузки; готовые версии не трогает | forbidden | AC-012-09 |

storage не зависит от audit: событие о несовпадении суммы записывает вызывающий модуль. Манифесты появятся вместе с файлами в отправке (решение 2 WORK-M1A-029). Файлы лежат в `FILES_ROOT` (WORK-CR-014), отклонённая загрузка на диск не пишется.

## content_management
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| validate_package(data, engines) | роль content с MFA | отчёт о пакете: ошибки с путями, номер релиза, число элементов, SHA-256; ничего не пишет, ошибки пакета идут в отчёте | forbidden, validation | WORK-FR-005 |
| publish_package(course, data, engines) | роль content с MFA | проверка пакета и одна транзакция: версии лекций, статей, шаблонов и заданий, затем ContentRelease, активным становится последним; тот же пакет для курса возвращает прежний релиз | forbidden, not_found, validation (с отчётом), conflict | WORK-FR-005 |
| list_releases(course) | роль content с MFA | релизы курса от новых к старым с признаком активного | forbidden | WORK-FR-005 |

## operations
`actor` первым аргументом получает каждая команда и запрос. Дополнения приняты в WORK-M1A-004.

| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| begin(kind, key, payload_hash) | модули | новая или существующая Operation; тот же ключ и хеш возвращает прежнюю | idempotency_mismatch | AC-009-11, 13, 16 |
| start(operation) | worker | queued -> running, attempts +1, номер попытки | conflict, not_found | AC-009-16 |
| heartbeat(operation, attempt) | worker | отметка живости running-операции своей попытки | conflict, not_found | AC-009-16 |
| succeed(operation, attempt, result_ref) | worker | running -> succeeded условным обновлением с проверкой попытки | conflict, not_found | AC-009-16 |
| fail(operation, attempt, code) | worker | running -> failed так же | conflict, not_found | AC-009-16 |
| mark_unknown(operation, attempt) | worker, планировщик | running -> unknown так же | conflict, not_found | AC-009-16 |
| reconcile(operation) | планировщик | сверка вида: done -> succeeded; not_done -> queued для retry_safe, иначе failed; undetermined -> unknown | conflict | AC-009-16 |
| register(kind, handler, reconcile, retry_safe) | модули при старте процесса | вид операции в реестре процесса; повтор вида запрещён; `actor` не получает | conflict | AC-009-16 |
| subscribe(event_type, consumer, handler) | модули при старте процесса | подписчик события в реестре процесса; `actor` не получает | | AC-010-13 |
| publish(event) | модули | OutboxMessage в текущей транзакции | | AC-009-03 |
| once(consumer, event_id) | потребители | false, если уже обработано | | AC-010-13 |
| stopped_events() | оператор | события, исчерпавшие запуски потребителя: event_id, type, created_at | | AC-010-13 |
| redeliver(event_id) | оператор через `manage.py redeliver_event <event_id>` или `--all` | attempts = 0, published_at = null | conflict, not_found | AC-010-13 |

Реестры видов и подписчиков держатся в памяти процесса и заполняются модулями из `AppConfig.ready`.

Отправка outbox: `relay_outbox(send, limit)` в `modules.operations.relay`, не команда контекста. Берёт неопубликованные сообщения через `select_for_update(skip_locked=True)`, при сбое отправки останавливается и оставляет остальные. `publish` и `once` вызываются только внутри транзакции вызывающего.

Подписка потребителей `subscribe(event_type, consumer, handler)` — такой же реестр в памяти процесса. Relay-задача отправляет сообщение задачей `operations.deliver_event`, та вызывает подписчиков под `once` в одной транзакции с эффектом и повторяется при сбое потребителя. Доставка, на которой гибнет процесс воркера, ограничена `MAX_CRASHES` (5) за час: дальше подписчики не вызываются, событие остаётся без `delivered_at`, и после окна попытки возобновляются. Счётчик лежит в Redis, при его очистке начинается заново; одновременные доставки тоже в нём, поэтому лишняя из них может быть пропущена и уйдёт повторно через sweeper. Всего на событие не больше `MAX_EVENT_ATTEMPTS` (30) запусков потребителя, счётчик `attempts` лежит в OutboxMessage и учитывает и исключения, и гибель процесса. Пауза перед повторной отправкой удваивается с каждым кругом из `EVENT_ROUND` (6) запусков: при пороге 120 секунд это 2, 4, 8 и 16 минут, всего около 30 минут. После предела sweeper событие не отправляет, в лог пишется `event delivery stopped`, строка остаётся без `delivered_at`. Оператор смотрит такие события командой `manage.py redeliver_event` и возвращает в очередь командой `manage.py redeliver_event <event_id>` (все сразу: `--all`). Повторный запрос пишется в лог. Обработчик вида сообщает, что эффекта точно не было, исключением `HandlerFailed(code)` (операция получает failed); любое другое исключение даёт unknown и сверку.

Sweeper (`worker.sweep`): running без пульса -> unknown условным обновлением по `heartbeat_at`; unknown -> сверка; queued старше порога доставляется снова, а ни разу не взятая всё реже: пауза удваивается до 8 порогов; событие, отправленное давно, без `delivered_at` и не исчерпавшее запуски, получает `published_at = null` и уходит снова. Пока работает обработчик, воркер сам шлёт heartbeat. Вид, которого нет в реестре процесса, даёт unknown, а не failed. Реестры видов и подписчиков заполняются при старте каждого процесса воркера, включая потомков пула; сбой регистрации подписок `workflows` останавливает процесс. Периодические `sweep` и `relay`, не взятые за 60 секунд, истекают и при гибели процесса в очередь не возвращаются. Текст исключения из задачи не выходит наружу, `CELERY_WORKER_HIJACK_ROOT_LOGGER` выключен, чтобы в воркере действовал общий формат логов без текста исключений.

Число захватов операции ограничено `MAX_DELIVERIES` (30): сверх него обработчики отправки, снимка, провижининга и проверки не делают работу, а сдаются так же, как после последней неудачной попытки. Это нужно, когда воркер гибнет на операции и до обработки исключения не доходит. `environments.drop` не ограничен, чтобы не оставлять базы.

FSM: queued -> running -> succeeded, failed, unknown; unknown -> succeeded, failed, queued (только через reconcile). Состояние хранится в PostgreSQL, доставка Celery источником не считается.

## audit
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| record(actor, action, object, reason, data) | модули | неизменяемое событие; секреты и тексты решений не принимаются | validation | AC-001-02, 11, 17; AC-002-01; AC-003-02; AC-010-03; AC-012-04 |
| events_for(object) | через workflow; студент видит события своей учётной записи | список | | AC-001-17 |
