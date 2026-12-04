# События

| Событие | Издатель | Потребители | Когда | Сценарии |
|---|---|---|---|---|
| SubmissionAccepted | assignments | workflow проверки; notifications (M1b) | в транзакции создания Submission | AC-009-03; AC-010-13 |

Схема: [submission-accepted](schemas/submission-accepted.schema.json). Доставка at-least-once, порядок не гарантирован, потребитель дедуплицирует по event_id. Новые необязательные поля совместимы, остальные изменения требуют новой version.
