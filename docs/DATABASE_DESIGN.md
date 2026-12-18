# Database design (`opslens` database)

ORM: `backend/app/database/models.py` · migration: `backend/alembic/versions/0001_initial_schema.py`.
All timestamps are `timestamptz` and written in UTC. Primary keys are UUIDs, except
`investigation_events` (bigserial) and `evidence` (server-generated `ev_xxxxxxxx`).

```mermaid
erDiagram
  incidents ||--o{ investigations : has
  investigations ||--o{ investigation_events : records
  investigations ||--o{ evidence : collects
  investigations ||--o{ hypotheses : evaluates
  investigations ||--o| reports : produces
  incidents ||--o{ scenario_runs : "created by (optional)"
  deployment_events
```

| Table | Purpose | Key constraints / indexes |
|---|---|---|
| `incidents` | reported incidents | severity ∈ {critical,high,medium,low}; status ∈ {open,investigating,completed,failed}; `end_time > start_time`; idx `created_at` |
| `investigations` | one agent run | status ∈ {pending,running,completed,failed}; mode ∈ {live,deterministic_demo}; **partial unique index on `incident_id` WHERE status IN (pending,running)**, which prevents duplicate concurrent investigations at the database level |
| `investigation_events` | audit timeline (node, tool, args, duration, status, evidence ids, error) | unique `(investigation_id, seq)`; status ∈ {pending,running,completed,failed,skipped} |
| `evidence` | concise evidence (not raw telemetry) incl. `signals` JSONB | source_type ∈ {PROMETHEUS,LOKI,TEMPO,DEPLOYMENT,SERVICE_HEALTH,SYSTEM_CORRELATION}; idx investigation, incident |
| `hypotheses` | latest verification state per (investigation, category, service) | unique key; status/verification checks |
| `reports` | final structured report (JSONB) + denormalised verdict | unique `investigation_id`; idx `incident_id` |
| `deployment_events` | deployment history | idx `(service_name, deployment_timestamp)`; commit SHA regex check |
| `scenario_runs` | demo runs and their observations | status check; idx `(scenario_id, started_at)` |

## Least privilege

`infrastructure/postgres/init/01-roles-and-databases.sh` creates `opslens_app` (owner),
`opslens_readonly` and `shop_app`. Migration 0001 grants `opslens_readonly` **column-level**
`SELECT (id, service_name, version, deployment_timestamp, commit_sha, change_summary)` on
`deployment_events` only. The role is also `default_transaction_read_only=on` with
`statement_timeout=5s`, and the backend's read-only engine sets read-only again per connection.
(Verified in this build: SELECT on other tables and on ungranted columns is denied, and
INSERT fails.)

## Persistence across restarts

Events, evidence and hypotheses are written while the investigation runs, and reports are
written at completion. On startup, `InvestigationService.recover_interrupted()` marks any
`pending`/`running` investigation as `failed` with "interrupted by backend restart". The graph
does not resume mid-run, which avoids replaying tool calls with stale state.

## Migrations and seed

```powershell
cd backend; .\.venv\Scripts\alembic.exe upgrade head
python ..\scripts\seed.py      # idempotent: only seeds an empty deployment_events table
```

Raw telemetry is not stored: Prometheus evidence keeps at most 30 downsampled points, Loki
evidence at most 30 sanitised sample lines, Tempo evidence per-trace aggregates, and every
tool's evidence is size-capped (8–32 KB).
