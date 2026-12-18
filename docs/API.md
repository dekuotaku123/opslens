# API (`/api/v1`)

Interactive OpenAPI docs: `http://127.0.0.1:8000/docs`. Errors always look like
`{"error": {"code": "...", "message": "...", "details": ...}}`. Stack traces are never returned.

| Method & path | Description |
|---|---|
| `GET /health` | backend liveness, agent mode, environment, fault-injection flag |
| `GET /health/dependencies` | PostgreSQL, Redis, Prometheus, Loki, Tempo, Collector, Grafana, Ollama |
| `GET /services` | inventory + live `/health` of each service |
| `GET /services/dependencies` | configured call graph (nodes, edges with protocol/operation/sync) |
| `GET /services/{id}` | one service (404 if unknown) |
| `GET /metrics/summary` | current values from Prometheus (cached 5 s in Redis); 503 `prometheus_unavailable` |
| `GET /metrics/services/{id}?minutes=5..360` | time series for that service's supported metrics |
| `POST /incidents` | create (validated: known service, window order, ≤ 24 h, not future; naive times = UTC) → 201 |
| `GET /incidents?limit&offset&status` | paginated list |
| `GET /incidents/{id}` | one incident |
| `POST /incidents/{id}/investigate` | body `{"mode": "live" \| "deterministic_demo"}` (optional) → 202; 409 `investigation_in_progress`; 503 `llm_unavailable` / `llm_model_missing` |
| `GET /incidents/{id}/investigation` | latest investigation, hypotheses and enforced limits |
| `GET /investigations?limit&offset` | recent investigations |
| `GET /incidents/{id}/events?after_seq&limit` | persisted audit events |
| `GET /incidents/{id}/events/stream` | **SSE**: `investigation_event`, `investigation_state`, `end` |
| `GET /incidents/{id}/evidence?limit&offset` | evidence of the latest investigation |
| `GET /evidence/{evidence_id}` | one evidence item (inspection) |
| `GET /incidents/{id}/report` | latest report (404 until one exists) |
| `GET /scenarios` | the five scenarios + whether fault injection is enabled |
| `POST /scenarios/{id}/start` | body `{"duration_seconds": 30..900}` → 201; 409 if running; 403 if disabled |
| `POST /scenarios/{id}/stop` | deactivate the faults (+ rollback deployment record for scenario 5) |
| `POST /scenarios/{id}/reset` | clear **all** faults on all services; close running runs |
| `POST /scenarios/{id}/run` | complete demo (baseline → fault → telemetry checks → incident → investigation → stop → recovery checks) → 202 |
| `GET /scenarios/{id}/status` | latest run (phase, observations) + live faults reported by the services |
| `GET /llm/status` | Ollama reachability, version, configured model, installed models, mode |
| `POST /llm/health-check` | real model checks: basic inference, structured output, native tool calling, tool selection + argument validation |

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/incidents -H "Content-Type: application/json" -d '{
  "title": "Checkout API p95 latency spike",
  "description": "Checkout API p95 latency increased from approximately 200 ms to 4,800 ms.",
  "affected_service": "order-service", "severity": "high",
  "start_time": "2026-12-14T10:00:00Z", "end_time": "2026-12-14T10:15:00Z"}'
curl -X POST http://127.0.0.1:8000/api/v1/incidents/<id>/investigate -H "Content-Type: application/json" -d '{"mode":"live"}'
```
