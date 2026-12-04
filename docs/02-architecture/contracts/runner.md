# Протокол runner

Внутренний HTTP по WORK-ADR-001. Django обращается только к runner, студент к нему доступа не имеет.

## Доступ
Каждый запрос несёт краткоживущую подписанную capability: audience, execution_id, db_name, generation, срок. Runner отклоняет чужую, просроченную или с прежней generation.

| Запрос | Тело | Ответы | Сценарии |
|---|---|---|---|
| POST /v1/executions | [runner-request](schemas/runner-request.schema.json) | 200 итог, 202 running, 409 generation или занятая сессия, 429, 503 | AC-007-01, 02, 13, 16; AC-006-07 |
| GET /v1/executions/{id} | | 200 состояние, 404 неизвестен | AC-007-11 |
| POST /v1/executions/{id}/cancel | | 200 фактическое состояние | AC-007-10 |
| POST /v1/sessions, DELETE /v1/sessions/{id} | generation | сессия; DELETE откатывает транзакцию | AC-007-03, 12 |

Ответы описаны в [runner-response](schemas/runner-response.schema.json).

## Правила
- Повторный POST с тем же execution_id возвращает состояние и не исполняет заново
- Django не повторяет POST после обрыва: только GET; ответ 404 или недоступность дают unknown
- Таймер отмены принадлежит runner, настройки сессии студента на него не влияют (AC-007-07)
- Результат ограничен max_rows и max_bytes с признаком truncated (AC-007-08)
- numeric передаётся строкой, NULL передаётся как null (AC-007-01)
- Команды одной сессии не исполняются параллельно (AC-007-16)
- Простой сессии дольше TTL приводит к откату и статусу expired (AC-007-12)

## Открыто
Алгоритм подписи capability и числа лимитов определяются в WORK-POC-01 и WORK-POC-15.
