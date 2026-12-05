# Backend Architecture

Django/DRF, drf-spectacular OpenAPI 3.1, публичные commands/queries/contracts/events/exceptions. ActorContext доверенный. CQRS Lite без event sourcing. Транзакционный outbox и inbox на обработчик; at-least-once, без глобального порядка. OCC expected_revision и fencing при мутации. Operation в PostgreSQL, polling с backoff; интерактивный SQL по WORK-ADR-001; неизвестный исход сверяется. Не использовать критические Django signals для академических переходов.

Статус: Draft; детализация и техническая проверка предстоят.
