# Архитектурные диаграммы

```mermaid
flowchart TD
 B[Browser] --> D[Django]
 D --> P[Platform PostgreSQL]
 D --> W[Outbox / Celery]
 W --> G[Execution Gateway]
 G --> PG[PostgreSQL Runner]
 G --> SQ[SQLite Runner]
 G --> PY[Python Runner M2]
 W --> S[Artifact Storage]
```

## Синхронные зависимости
```mermaid
flowchart LR
 identity --> audit
 academic_structure --> identity
 academic_structure --> audit
 environments --> storage
 environments --> operations
 environments --> audit
 knowledge --> storage
 courses --> academic_structure
 courses --> knowledge
 courses --> audit
 courses --> identity
 execution --> environments
 execution --> storage
 execution --> operations
 execution --> audit
 backup --> environments
 backup --> storage
 backup --> operations
 backup --> audit
 notebooks --> storage
 notebooks --> operations
 notebooks --> audit
 assignments --> courses
 assignments --> environments
 assignments --> notebooks
 assignments --> storage
 assignments --> operations
 assignments --> audit
 projects --> courses
 projects --> environments
 projects --> notebooks
 projects --> storage
 projects --> operations
 projects --> audit
 assessment --> assignments
 assessment --> projects
 assessment --> execution
 assessment --> storage
 assessment --> operations
 assessment --> audit
 competencies --> assessment
 attestation --> courses
 attestation --> assessment
 attestation --> competencies
 attestation --> environments
 attestation --> operations
 attestation --> audit
 ai_assistant --> courses
 ai_assistant --> knowledge
 ai_assistant --> assignments
 ai_assistant --> projects
 ai_assistant --> notebooks
 ai_assistant --> execution
 ai_assistant --> operations
 ai_assistant --> audit
 analytics --> academic_structure
 analytics --> operations
 analytics --> storage
 notifications --> identity
 notifications --> academic_structure
 notifications --> operations
 content_management --> courses
 content_management --> knowledge
 content_management --> assignments
 content_management --> projects
 content_management --> assessment
 content_management --> competencies
 content_management --> attestation
 content_management --> notebooks
 content_management --> storage
 content_management --> operations
 content_management --> audit
```
