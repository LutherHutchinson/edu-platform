# Доступ и курс

## identity
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| register(email, password, full_name) | гость | всегда одинаковый ответ, в том числе для занятого email | validation, rate_limited | AC-001-01, 06, 07 |
| own_name() | вошедший пользователь | своё имя для меню | forbidden | WORK-M1A-023 |
| own_email() | вошедший пользователь | своя почта для меню аккаунта | forbidden | WORK-M1A-024 |
| authenticate(email, password, totp) | гость | сессия; сотруднику нужен TOTP | unauthenticated, rate_limited | AC-001-10, 11 |
| assign_role / revoke_role(user, role, scope) | admin | отзыв действует со следующего запроса | conflict | AC-001-06, 14 |
| issue_password_reset(user) | teacher с MFA обычной учётной записи, admin с MFA сотруднику; область преподавателя проверяет workflow | токен показывается один раз; прежние неиспользованные токены пользователя закрываются | forbidden, not_found | AC-001-17, 20 |
| reset_password(token, password) | гость | меняет пароль, увеличивает session_epoch; неизвестный, просроченный, использованный токен и токен заблокированного пользователя дают один conflict | validation, conflict | AC-001-08, 17, 22 |
| change_password(current, new, totp) | вошедший пользователь, только свой пароль | новая эпоха сессии; другие сессии и ссылки сброса перестают действовать; сотруднику нужен TOTP; лимит общий со входом | unauthenticated, validation, conflict, rate_limited | WORK-M1A-024 |
| find_account(email) | teacher или admin с MFA | UUID учётной записи; прямого веб-доступа нет, используется workflow | forbidden, not_found | AC-001-20 |
| get_actor(session) | система | ActorContext | unauthenticated | AC-001-14 |
| find_user(email) | admin с MFA | UUID пользователя | forbidden, not_found | |
| get_users(users) | teacher или admin с MFA | email и ФИО по списку UUID; прямого веб-доступа нет, область проверяет вызывающий | forbidden | |
| reserve_attempts(wanted) | модули | занимает по попытке в счётчиках (kind, value, limit), kind вида модуль.имя | rate_limited, validation | AC-001-11 |
| refund_attempts(attempts) | модули | возвращает занятые попытки | | AC-001-11 |
| bootstrap_admin(email) | служебная команда без веб-доступа, пока нет ни одного admin | роль admin уже зарегистрированному пользователю, пишет аудит | not_found, conflict | |
| enroll_totp(email, password) | сотрудник без подтверждённого устройства | секрет нового устройства | unauthenticated, conflict, rate_limited | |
| confirm_totp(email, password, totp) | сотрудник без подтверждённого устройства | устройство подтверждено | unauthenticated, validation, conflict, rate_limited | |

Область преподавателя identity не знает: её проверяет workflow сброса пароля, прямого веб-доступа к issue_password_reset нет.

## academic_structure
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| create_group(code, title, admission_year) | admin с MFA | новая группа | validation, conflict | |
| add_membership(user, group) | через courses.approve_join | активное членство; повтор для той же группы возвращает действующее; другая или закрытая группа даёт conflict | conflict | AC-001-02 |
| get_groups(groups) | модули | код и название по списку UUID | | |
| transfer(user, to_group, reason, expected_version) | transfer_officer или admin, оба с MFA | закрывает старое членство, открывает новое, пишет StudentTransfer; expected_version это версия действующего членства; перевод в текущую группу возвращает действующее членство без записи; студент без членства или неизвестный даёт not_found | validation, forbidden, not_found, conflict, version_conflict | AC-002-01, 04, 06, 07, 10 |
| current_membership(user) | transfer_officer, admin или teacher с MFA | действующее членство с версией или пусто | forbidden | AC-002-10 |
| current_group(user) | модули | группа или пусто | | AC-002-03, 05, 08 |
| current_students(groups) | teacher или admin с MFA; область проверяет вызывающий | UUID студентов с действующим членством в группах | forbidden | AC-009-12 |
| transfer_history(user) | transfer_officer, admin или teacher с MFA; область проверяет workflow, прямого веб-доступа нет | записи переводов по порядку | forbidden | AC-002-01 |

## courses
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| offering_course(offering) | преподаватель всего потока | uuid курса потока; преподаватель одной группы получает forbidden | forbidden, not_found | AC-003-14 |
| course_of(offering) | зачисленный студент, преподаватель потока | uuid курса потока; остальным один not_found | forbidden, not_found | AC-006-01 |
| get_course(course) | роль content с MFA, admin с MFA | CourseRef для публикации заданий | forbidden, not_found | AC-010-11 |
| list_courses() | роль content с MFA, admin с MFA | все курсы по коду: CourseRef | forbidden | WORK-M1A-027 |
| offering_content_rules(offering, group) | преподаватель области | действующие правила доступности и последние групповые сроки с номерами версий; личные продления не входят | forbidden, not_found | WORK-M1A-027 |
| create_course(code, title) | admin с MFA | новый курс | validation, conflict | |
| create_release(course) | admin с MFA | релиз со следующим номером, rules и published_at пусты | not_found | |
| create_offering(release, title, starts_on, ends_on, groups) | admin с MFA | поток со статусом active и его группы | validation, not_found | |
| assign_teacher(offering, user, group) | admin с MFA | назначение на группу, без группы на весь поток | validation, conflict, not_found | |
| teaching_offerings() | преподаватель с MFA | потоки и группы своей области | | |
| offering_invites(offering) | преподаватель области | коды без самих значений | | |
| pending_requests(offering) | преподаватель области | заявки своей области с ФИО и email | | |
| my_requests() | студент | свои заявки и зачисления | unauthenticated | |
| my_offerings() | студент | потоки с активным зачислением: название потока и курса, даты | unauthenticated, forbidden | WORK-M1A-018 |
| offering_schedule(offering) | зачисленный студент | поток и все цели его текущей группы с датами открытия и закрытия; остальным один not_found | unauthenticated, forbidden, validation, not_found | WORK-M1A-018 |
| effective_deadlines(user, offering, assignments) | модули от имени самого студента | effective_deadline для списка заданий одним запросом; задания без срока пропущены | forbidden, validation | WORK-M1A-018 |
| create_invite(offering, group, expires_at, max_uses) | преподаватель области | код, показывается один раз | validation | AC-001-12 |
| disable_invite(invite) | преподаватель области | прежние зачисления сохраняются | | AC-001-04, 12 |
| request_join(code) | студент | JoinRequest pending; повтор возвращает существующий; использование кода списывается здесь | validation, conflict, rate_limited | AC-001-03, 04, 11, 13, 15, 16 |
| approve_join(requests) | преподаватель области | Enrollment и членство; отдельный результат по каждому запросу, отказ по одному не отменяет остальные | conflict | AC-001-02, 19, 21 |
| reject_join(request) | преподаватель области | статус rejected | conflict | AC-001-18, 21 |
| set_availability(offering, group, target, opens_at, closes_at, expected_version) | преподаватель группы | правило доступности; target: тип и uuid, в M1a тип только `resource`; expected_version пуст при создании, иначе версия правила; возвращает правило с новой версией | validation, forbidden, not_found, version_conflict | AC-003-01, 05, 06, 07, 12 |
| set_deadline(scope, assignment, due_at, cutoff_at, reason, expected_number) | преподаватель группы | новая версия Deadline; scope: DeadlineScope из потока, группы и необязательного студента (со студентом личное продление); expected_number пуст при первой версии, иначе номер последней; возвращает DeadlineRef | validation, forbidden, not_found, version_conflict | AC-003-02, 03, 05, 06, 12, 15 |
| check_access(user, offering, target, at) | модули от имени самого студента | доступно (возврат None) или not_found по времени `at` с часовым поясом; user должен совпадать с актором, иначе forbidden; одинаковый not_found для всех причин отказа | forbidden, not_found, validation | AC-003-04, 10, 11; AC-001-05, 09; AC-004-06 |
| effective_deadline(user, offering, assignment) | модули от имени самого студента | последняя личная версия, иначе последняя групповая версия текущей группы; DeadlineRef или None; user должен совпадать с актором (forbidden); без зачисления None | forbidden, validation | AC-003-08, 09, 13; AC-002-08, 09; AC-009-19 |
| enrollment_of(user, offering) | модули от имени самого студента | uuid активного зачисления студента в потоке или None; нужен событию SubmissionAccepted; user должен совпадать с актором (forbidden) | forbidden, validation | AC-009-03 |
| teaches(user, offering) | workflows; teacher с MFA | да, если у студента есть активное зачисление на поток преподавателя и текущая группа студента в области преподавателя (назначение на весь поток покрывает любую группу); offering можно не указывать, тогда учитывается любой поток преподавателя; с offering только зачисление в этом потоке, так отправку смотрит преподаватель её потока | forbidden | AC-002-03, 05; AC-001-19, 20 |
| reviewed_students(offering) | преподаватель потока с MFA | UUID студентов с активным зачислением из его групп; преподаватель всего потока видит всех зачисленных | forbidden, not_found | AC-009-12, AC-010-06 |

Правило доступности с целью `article` принимается, но на чтение статей не влияет (решение WORK-M1A-018).

## knowledge
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| load_lecture(course, slug, markdown, attachments, checksum, expected_number) | роль content с MFA | новая неизменяемая версия лекции курса, переключение current атомарно; attachments это до 10 версий файлов storage: новые только свои и с верной суммой, уже приложенные к текущей версии переносятся без проверки; expected_number необязателен: номер текущей версии, 0 у ещё не опубликованной | validation, forbidden, version_conflict | AC-004-01, 03, 05, 08, 09 |
| load_article(slug, markdown, checksum, subject, topic, expected_number) | роль content с MFA | новая неизменяемая версия статьи справочника; subject и topic необязательны, до 63 печатных знаков, без них остаются прежние; expected_number как у load_lecture | validation, forbidden, version_conflict | AC-004-02, 03, 05, 08, 09 |
| get_lecture(lecture) | вошедший пользователь, только через workflow доступа | MaterialView: безопасный HTML текущей версии, строится при чтении; без записи и событий | forbidden, validation, not_found | AC-004-01, 02, 04, 07 |
| get_article(article) | вошедший пользователь, только через workflow доступа | MaterialView статьи справочника с названием, course_uuid пусто | forbidden, validation, not_found | AC-004-02, 04, 07 |
| lecture_titles(course, uuids) | вошедший пользователь, только через workflow доступа | названия опубликованных лекций курса: первый заголовок Markdown, без него slug; текст не отдаётся; без uuids все лекции курса | forbidden | WORK-M1A-018 |
| article_cards() | вошедший пользователь, только через workflow доступа | ArticleCard всех опубликованных статей по алфавиту: название, предмет, тема, HTML первого абзаца и первого блока кода | forbidden | WORK-CR-007 |
| search_articles(query) | вошедший пользователь, только через workflow доступа | uuid опубликованных статей, где запрос есть в тексте или slug, без учёта регистра | forbidden | WORK-M1A-023 |
| list_lectures(course) | роль content с MFA | опубликованные лекции курса: uuid, slug, название, номер текущей версии | forbidden, validation | WORK-M1A-027 |
| list_articles() | роль content с MFA | опубликованные статьи справочника, поля как у list_lectures | forbidden | WORK-M1A-027 |
| lecture_source(lecture) | роль content с MFA | исходный Markdown текущей версии лекции для новой редакции | forbidden, validation, not_found | WORK-M1A-027 |
| article_source(article) | роль content с MFA | то же для статьи, ещё subject и topic | forbidden, validation, not_found | WORK-M1A-027 |
| preview(markdown) | роль content с MFA | название и безопасный HTML черновика, как увидит студент; ничего не сохраняет | forbidden, validation | AC-004-04, 05 |

Чтение материала не публикует событий прогресса и не меняет оценки.

## projects
| Команда или запрос | Кто | Вход и результат | Ошибки | Сценарии |
|---|---|---|---|---|
| open_project(offering) | студент с активным зачислением | проект на зачисление; повтор и две вкладки возвращают тот же | forbidden, validation, not_found | WORK-FR-011 |
| add_topic(offering, title) | преподаватель потока с MFA | тема потока; повтор названия возвращает прежнюю | forbidden, validation, not_found | WORK-FR-011 |
| add_stage(offering, position, title, due_at) | преподаватель потока с MFA | этап потока; порядок уникален в потоке, срок с часовым поясом | forbidden, validation, not_found, conflict | WORK-FR-011 |
| choose_topic(project, topic) | владелец проекта | выбор темы своего потока до подтверждения | forbidden, validation, not_found, conflict | WORK-FR-011 |
| confirm_topic(project) | преподаватель из области студента | подтверждает выбранную тему; повтор безвреден | forbidden, validation, not_found | WORK-FR-011 |
| assign_context(project, context, reason) | преподаватель из области студента | контекст apk или digital_services, причина обязательна, строка истории и событие аудита | forbidden, validation, not_found | WORK-FR-011 |
| hold_project(project) | владелец проекта с активным зачислением | держит проект до конца транзакции вызывающего: параллельное начало SQL-сессии из двух вкладок даёт одну сессию | forbidden, validation, not_found | WORK-FR-011 |
| open_environment(project, engine) | владелец проекта с активным зачислением | постоянная среда проекта через environments; подмена движка отклоняется | forbidden, validation, not_found | WORK-FR-011 |
| create_checkpoint(project, label) | владелец проекта с активным зачислением | контрольная точка: заморозка среды, снимок, разморозка; не больше 10 своих точек на проект, точки перед закрытием этапов не считаются | forbidden, validation, not_found, conflict, unavailable | WORK-FR-011 |
| restore_checkpoint(project, checkpoint) | владелец проекта с активным зачислением | новое поколение среды из точки; повреждённая точка отклоняется до переключения | forbidden, validation, not_found, conflict, busy, snapshot_damaged, unavailable | WORK-FR-011 |
| list_checkpoints(project) | владелец проекта, преподаватель из области | точки проекта, новые сверху | forbidden, not_found | WORK-FR-011 |
| submit_stage(project, stage, note) | владелец проекта с активным зачислением | неизменяемая сдача: снимок среды проекта с контрольной суммой и заметка до 2000 знаков; одна на этап, повтор возвращает ту же; после закрытия отклоняется; файлов в сдаче нет | forbidden, validation, not_found, conflict, unavailable | WORK-FR-011 |
| close_stage(project, stage) | преподаватель из области студента | закрытие этапа для проекта; повтор возвращает то же; оценку не пишет и не меняет; без сдачи сначала сохраняется контрольная точка, её отказ закрытию не мешает и пишется в аудит | forbidden, validation, not_found | WORK-FR-011 |
| list_submissions(project) | владелец проекта, преподаватель из области | сдачи по порядку этапов | forbidden, not_found | WORK-FR-011 |
| list_closures(project) | владелец проекта, преподаватель из области | закрытые этапы по порядку | forbidden, not_found | WORK-FR-011 |
| my_project(offering) | вошедший | свой проект потока или None | forbidden | WORK-FR-011 |
| list_topics(offering) | студент потока, преподаватель потока | темы потока | forbidden, not_found | WORK-FR-011 |
| list_stages(offering) | студент потока, преподаватель потока | этапы потока по порядку | forbidden, not_found | WORK-FR-011 |
| offering_projects(offering) | преподаватель с MFA | проекты студентов из его области | forbidden, not_found | WORK-FR-011 |
| context_history(project) | владелец проекта, преподаватель из области | история смен контекста | forbidden, not_found | WORK-FR-011 |
