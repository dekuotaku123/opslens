# Architecture

## Components

| Component | Runs | Code | Role |
|---|---|---|---|
| OpsLens backend | native (Windows) | `backend/app` | API, agent orchestration, tools, evidence, verification, reports, scenarios |
| Frontend | native (Vite) | `frontend/src` | 7-page dashboard; `/api` proxied to the backend |
| Ollama + `qwen3.5:4b` | native | — | local inference (127.0.0.1:11434) |
| user-service | Docker | `services/opslens_services/user_service` | user lookups (seeded 500 users; every 50th inactive) |
| order-service | Docker | `.../order_service` | checkout orchestration |
| payment-service | Docker | `.../payment_service` | authorisation, persistence, settlement enqueue; pool 5 / overflow 0 / timeout 2 s |
| payment-worker | Docker | `.../payment_worker` | Redis Streams consumer group `settlement-workers` |
| PostgreSQL 16 | Docker | `infrastructure/postgres` | `opslens` DB (backend) + `shop` DB (services) |
| Redis 7.4 | Docker | — | `payments:settlement` stream (db 0), backend cache (db 1) |
| OTel Collector | Docker | `infrastructure/otel` | OTLP in → Tempo (traces) + Loki `/otlp` (logs) |
| Prometheus / Loki / Tempo | Docker | `infrastructure/*` | metrics / logs / traces storage + query APIs |
| Grafana (profile) | Docker | `infrastructure/grafana` | provisioned datasources + 11-panel dashboard |

## Service communication (implemented, not illustrative)

```mermaid
sequenceDiagram
  participant C as Client
  participant O as order-service
  participant U as user-service
  participant P as payment-service
  participant DB as PostgreSQL
  participant R as Redis Stream
  participant W as payment-worker
  C->>O: POST /orders
  O->>U: GET /users/{id} (retry x3, idempotent)
  U->>DB: SELECT users
  O->>DB: INSERT orders (pending)
  O->>P: POST /payments (Idempotency-Key = order id; retry once on connect error only)
  P->>P: payment.provider.authorize (simulated provider)
  P->>DB: tx: idempotency check, INSERT payments
  P->>R: XADD payments:settlement MAXLEN~10000 {payment_id, traceparent}
  P-->>O: 201 authorized
  O->>DB: UPDATE orders payment_authorized
  O-->>C: 201
  W->>R: XREADGROUP settlement-workers
  W->>DB: UPDATE payments settled
  W->>R: XACK
```

Failure handling: user-service timeouts and connection errors are retried (GET is idempotent).
The payment POST is retried **only** on connection errors and carries an idempotency key, so a
retry cannot double-charge; timeouts are never retried. A downstream 5xx becomes 502 and the
order is marked `payment_failed`. Pool-acquisition timeouts become 503 `db_pool_timeout`.
Unacknowledged worker messages are reclaimed with `XAUTOCLAIM` after 30 s, and dead-lettered to
`payments:settlement:dlq` after 5 deliveries.

The configured graph used by the agent (`backend/app/diagnostics/catalog.py`) mirrors exactly
these calls.

## Telemetry flow

```mermaid
flowchart LR
  S[services] -- "/metrics (prometheus_client)" --> PR[Prometheus 5s scrape]
  S -- "OTLP/HTTP traces" --> OC[Collector] --> TE[Tempo]
  S -- "OTLP/HTTP logs (+ JSON stdout)" --> OC --> LO["Loki /otlp"]
  BE[OpsLens tools] -- "query_range templates" --> PR
  BE -- "LogQL query_range" --> LO
  BE -- "TraceQL /api/search + /api/v2/traces" --> TE
```

## Agent state graph

```mermaid
flowchart TD
  A[validate_incident] --> B[collect_initial_context]
  B --> C[plan_investigation]
  C --> D[validate_planned_tools]
  D --> E[execute_diagnostic_tools]
  E --> F[collect_evidence]
  F --> G[analyze_evidence]
  G --> H[generate_hypotheses]
  H --> I[verify_hypotheses]
  I -- "more evidence needed & budget left" --> J[generate_next_plan]
  J --> D
  I -- "otherwise" --> K[generate_report]
  K --> L[validate_report_evidence]
  L --> M[complete]
```

Any node failure sets `execution_status=failed`, and the conditional edges then route straight
to `END`. See [AGENT_DESIGN.md](AGENT_DESIGN.md).

## Database architecture

Two logical databases on one PostgreSQL instance:
- `opslens` (owner `opslens_app`): incidents, investigations, investigation_events, evidence,
  hypotheses, reports, deployment_events, scenario_runs. See [DATABASE_DESIGN.md](DATABASE_DESIGN.md).
- `shop` (owner `shop_app`): users, orders, payments, each table created by its owning service.

`opslens_readonly` (used only by the deployment-history tool) has column-level `SELECT` on
`deployment_events` and nothing else. It is also forced read-only with a 5 s statement timeout.

## Fault injection

Faults live **inside the services** (`common/faults.py`):
- They're mounted only when `FAULT_INJECTION_ENABLED=true`, `ENVIRONMENT=development` and an
  admin token of at least 8 characters is set; otherwise the routes don't exist (404).
- The token is compared in constant time. Every parameter is validated and capped
  (latency ≤ 5 s, hold ≤ 3 s, memory ≤ 1024 MB hard cap, TTL ≤ `FAULT_MAX_DURATION_SECONDS`).
- Each fault expires automatically inside the service even if the backend dies.
- Control actions are written to stdout only, never exported to Loki.

The backend's `ScenarioManager` drives these APIs. It records deployment events for scenario 5
and resets everything on stop, reset, expiry and backend shutdown.
