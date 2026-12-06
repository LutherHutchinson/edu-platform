# Доступ и курс

## identity
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| User | email, password_hash, full_name, status, is_staff_account, session_epoch | email уникален без учёта регистра; status: active, blocked; смена session_epoch отзывает сессии | AC-001-01, 07, 17 |
| RoleAssignment | user, role, scope_type, scope_uuid, granted_by, revoked_at | одна активная на user, role, scope; роли: teacher, admin, content, transfer_officer | AC-001-06, 14; AC-002-04 |
| PasswordResetToken | user, token_hash, issued_by, expires_at, used_at | хранится только хеш; срок 24 часа; одно использование через условное обновление | AC-001-08, 17, 20, 22 |
| TotpDevice | user, secret_encrypted, confirmed_at, last_used_step | одно активное на сотрудника; шаг не принимается повторно | AC-001-10 |
| LoginThrottle | key, window_started_at, count | техническая; unique key и window_started_at; лимит попыток входа и регистрации без Redis | AC-001-11 |

Студент не получает RoleAssignment: его права следуют из Enrollment. Сессии берутся из Django.

## academic_structure
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| Group | code, title, admission_year, closed_at | code уникален; в закрытую группу не переводят | AC-002-06 |
| GroupMembership | group, user, started_at, ended_at | одно активное членство на студента (частичный unique при ended_at is null) | AC-002-01, 10 |
| StudentTransfer | user, from_group, to_group, reason, performed_by | неизменяема; reason обязателен; from_group отличается от to_group | AC-002-01, 07 |

## courses
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| CourseDefinition | code, title | code уникален | |
| CourseRelease | course, number, rules, published_at | unique course и number; неизменяем после публикации | |
| CourseOffering | release, title, starts_on, ends_on, status | status: draft, active, closed | |
| OfferingGroup | offering, group | unique offering и group | AC-003-10 |
| CourseTeacherAssignment | offering, user, group (пусто: весь поток), ended_at | одна активная на offering, user, group | AC-003-05; AC-001-19 |
| InviteCode | offering, group, code_hash, expires_at, max_uses, used_count, disabled_at, created_by | code_hash уникален; expires_at обязателен; used_count не больше max_uses, строка блокируется при вводе | AC-001-04, 12, 16 |
| JoinRequest | invite_code, user, offering, status, decided_by, decided_at | status: pending, approved, rejected; один pending на user и offering | AC-001-03, 13, 15, 18, 21 |
| Enrollment | offering, user, status | unique offering и user; status: active, withdrawn; переживает перевод между группами | AC-001-02; AC-002-02 |
| AvailabilityRule | offering, group, target_type, target_uuid, opens_at, closes_at | unique offering, group, target; closes_at позже opens_at; нет правила значит закрыто | AC-003-01, 04, 07, 11 |
| Deadline | offering, group или enrollment, assignment_uuid, number, due_at, cutoff_at, reason, set_by | версии только добавляются, unique по области, заданию и number; заполнено ровно одно из group и enrollment; cutoff_at не раньше due_at | AC-003-02, 03, 08, 12, 13, 15 |

В M1a-009 `assignment_uuid` без внешнего ключа до появления заданий (WORK-M1A-010); `cutoff_at` необязательна, если задана, то не раньше `due_at`; `reason` обязательна, до 500 знаков; для личного срока поле `group` пусто, группа берётся из текущего членства студента.

Действующий срок: последняя версия личного Deadline, если её нет, то группового. Группа берётся из активного GroupMembership, поэтому после перевода черновики получают новые сроки (AC-002-08).

Вступление: workflow подтверждения одной транзакцией переводит JoinRequest в approved, создаёт Enrollment и GroupMembership. Если у студента уже есть членство в другой группе, подтверждение отклоняется и требуется перевод.

## knowledge
| Сущность | Поля | Ограничения и состояния | Сценарии |
|---|---|---|---|
| Lecture | course_uuid, slug, current_version | unique course_uuid и slug | AC-004-01 |
| LectureVersion | lecture, number, markdown, checksum, attachments | неизменяема; unique lecture и number; HTML из Markdown санитизируется | AC-004-03, 04, 08, 09 |
| ReferenceArticle | slug, current_version | slug уникален | AC-004-02 |
| ReferenceArticleVersion | article, number, markdown, checksum | как LectureVersion | |

knowledge не зависит от courses, поэтому курс указан через course_uuid. Доступ к странице проверяет workflow по AvailabilityRule.
