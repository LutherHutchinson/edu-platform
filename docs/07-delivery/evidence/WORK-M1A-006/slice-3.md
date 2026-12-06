# WORK-M1A-006 — срез 3: коды вступления и заявки

Паспорт: [WORK-M1A-006](../../WORK-M1A-006.md). Окружение как в [срезе 1](slice-1.md).

## Изменения
- `courses`: InviteCode, JoinRequest, Enrollment, `create_invite`, `disable_invite`, `request_join`; права `edu_app` без DELETE
- `identity`: `reserve_attempts`, `refund_attempts`, DTO `ThrottleAttempt`
- настройки `JOIN_FAILURE_LIMIT`, `JOIN_ADDR_LIMIT`; лимиты записаны в OQ-W17

## RED
`pytest tests/modules/courses tests/modules/identity/test_identity_attempts.py`, exit 2: в `courses` нет новых исключений, моделей и команд, в `identity` нет счётчиков. Тесты в коммите `test: cover invite codes and join requests`. Тест прав `edu_app` на новые таблицы добавлен после этого прогона.

## GREEN
| Проверка | Результат |
|---|---|
| `pytest tests` | 506 passed, exit 0 |
| `ruff check .`, `ruff format --check .` | без замечаний |
| `makemigrations --check --dry-run`, `migrate` под ролью владельца | изменений нет, выполнен |
| `tools/check_arch.py`, `tools/check_docs.py` | ok |

Первый прогон после реализации не собрался: помощник тестов `courses` назывался как помощник `identity`. Переименован в `course_support.py`.

## Трассировка
| Сценарий | Тесты `tests/modules/courses/` |
|---|---|
| AC-001-03 | `test_code_creates_pending_request_without_access` |
| AC-001-04, F-ENR-02 | `test_bad_codes_look_the_same` |
| AC-001-11, F-ENR-06 | `test_wrong_codes_exhaust_user_limit`, `test_wrong_codes_exhaust_address_limit`, `test_successful_entries_are_free` |
| AC-001-12 | `test_disabling_keeps_enrollments` |
| AC-001-13 | `test_repeat_returns_existing_request` |
| AC-001-15, 16 | `test_double_entry_creates_one_request`, `test_last_use_is_taken_once` |
| F-ENR-01 | `test_only_teacher_with_mfa_creates_invite`, `test_invalid_invite_is_rejected` |
| F-ENR-03, 04, 05 | `test_code_value_is_not_stored`, `test_staff_cannot_join`, `test_rejected_request_can_be_repeated` |
| F-ENR-07 | `test_disable_and_request_do_not_overlap` |
| F-ENR-14, часть request_join | `test_closed_offering_takes_no_requests` |

Подтверждение заявок появится в срезе 4: до этого тесты создают Enrollment и решения напрямую в таблицах.

## Решения сверх паспорта
- Преподаватель без назначения в потоке получает not_found, с назначением на другую группу того же потока forbidden
- Гость получает unauthenticated
- В алфавите кода нет I, L, O, U; код выдаётся группами по 4 знака
- Лимит тратят только неверные коды: conflict закрытого потока попытку возвращает
- Повторное отключение кода ничего не меняет

## Не проверено
- `.env.example` не дополнен новыми переменными, у обеих есть значения по умолчанию
- Адрес клиента в `request_join` передаст веб-слой в срезе 4
- CI на GitHub и независимое ревью
