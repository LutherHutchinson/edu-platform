# Архитектурные диаграммы

```mermaid
flowchart TD
 B[Browser] --> D[Django]
 D --> P[Platform PostgreSQL]
 D --> W[Outbox / Celery]
 D --> G[Execution Gateway]
 W --> G
 G --> PG[PostgreSQL Runner]
 G --> SQ[SQLite Runner]
 G --> PY[Python Runner M2]
 W --> S[Artifact Storage]
```

## Синхронные зависимости
```mermaid
flowchart LR
 courses --> academic_structure
 courses --> knowledge
 courses --> audit
 courses --> identity
 assignments --> courses
 assignments --> environments
 assignments --> notebooks
 assignments --> storage
 assignments --> operations
 assignments --> audit
 assignments --> identity
 projects --> courses
 projects --> environments
 projects --> notebooks
 projects --> storage
 projects --> operations
 projects --> audit
 projects --> identity
 assessment --> assignments
 assessment --> projects
 assessment --> execution
 assessment --> storage
 assessment --> operations
 assessment --> audit
 assessment --> identity
 attestation --> courses
 attestation --> assessment
 attestation --> competencies
 attestation --> environments
 attestation --> operations
 attestation --> audit
 attestation --> identity
 competencies --> assessment
 competencies --> identity
 knowledge --> storage
 knowledge --> audit
 knowledge --> identity
 notebooks --> storage
 notebooks --> operations
 notebooks --> audit
 notebooks --> identity
 content_management --> courses
 content_management --> knowledge
 content_management --> assignments
 content_management --> projects
 content_management --> assessment
 content_management --> competencies
 content_management --> attestation
 content_management --> notebooks
 content_management --> environments
 content_management --> storage
 content_management --> operations
 content_management --> audit
 content_management --> identity
 ai_assistant --> courses
 ai_assistant --> knowledge
 ai_assistant --> assignments
 ai_assistant --> projects
 ai_assistant --> notebooks
 ai_assistant --> execution
 ai_assistant --> operations
 ai_assistant --> audit
 ai_assistant --> identity
 identity --> audit
 academic_structure --> identity
 academic_structure --> audit
 analytics --> academic_structure
 analytics --> operations
 analytics --> storage
 analytics --> identity
 notifications --> identity
 notifications --> academic_structure
 notifications --> operations
 environments --> storage
 environments --> operations
 environments --> audit
 environments --> identity
 execution --> environments
 execution --> storage
 execution --> operations
 execution --> audit
 execution --> identity
 storage --> identity
 backup --> environments
 backup --> storage
 backup --> operations
 backup --> audit
 backup --> identity
 operations --> identity
```
