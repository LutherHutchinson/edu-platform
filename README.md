# Architecture Baseline 1.0 — Foundation, рабочая редакция

Статус: Draft. G0 не пройден. Это первый пакет, не полная поставка. Источники зарегистрированы по SHA-256; содержательная сверка не завершена. Поздние явно согласованные решения имеют приоритет над прежними редакциями. Новые предложения не считаются утверждёнными.

## Навигация
- `source-register.yaml` — инвентаризация исходников.
- `docs/01-product/product-foundation.md` — продуктовые границы.
- `docs/02-architecture/module-registry.yaml` — каталог модулей.
- `docs/02-architecture/reconciliation.md` — начальные противоречия и открытые вопросы.
- `docs/05-development/development-method.md` — согласованная политика разработки (Risk-Based TDD).
- `docs/06-quality/g0-status.md` — ограничения готовности.
- `AGENTS.md` — начальные ограничения для агентов.

## Обновление Governance
Корневой AGENTS.md переработан; шаблоны и политики находятся в `docs/05-development/agent-governance/`. Локальные инструкции будут размещены при создании соответствующих подсистем. Полная консолидация DoR/DoD и автоматические проверки ещё не завершены.

## Уточнение назначения
Платформа предназначена для IT-дисциплин высшего образования. Первая дисциплина — «Технологии хранения и управления данными в АПК». Её специфические правила не являются глобальными ограничениями.

## Product Documentation — рабочее дополнение
- `docs/01-product/prd.md` — начальный PRD.
- `docs/01-product/requirements.yaml` — 30 укрупнённых требований с временными ID.
- `docs/01-product/academic-alignment.md` — сверка с РПД.
- `docs/01-product/open-questions.yaml` — открытые вопросы.

## Редакция 0.9.3 — многодиалектная архитектура
Согласованы 16 уточнений образовательной модели и СУБД. См. `docs/02-architecture/database-engines.md`, `docs/02-architecture/database-engine-registry.yaml`, `docs/06-quality/sqlite-validation.md`. Реестр требований расширен до 30 укрупнённых записей. G0 не пройден.

## 0.9.4 Architecture Documentation
См. `docs/02-architecture/sdd.md`, `module-registry.yaml`, `modules/`, `dependencies.yaml`, `data-ownership.yaml`, `adr-index.yaml`, `architecture-review.md`. Рабочая редакция; G0 не пройден.

## Кроссмодельная разработка
`AGENTS.md` — канонический источник; `CLAUDE.md` — побайтовая копия для Claude Code. При изменении AGENTS.md синхронизировать соответствующий CLAUDE.md. Правило распространяется на будущие локальные инструкции. Проверка идентичности в CI предстоит.
