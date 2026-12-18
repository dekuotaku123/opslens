# OpsLens — BUILD_STATE

_Read this first when resuming work. It records what is built and what was actually verified._

## Current phase
Phase 12 (final verification) **complete in the build environment**. The next phase is
first-run verification on the target Windows machine (see "Next task").

## Build environment (where this code was produced and tested)
- Linux cloud sandbox: 2 vCPU / 7 GB RAM, Python 3.12.3 (uv venv), Node 22, PostgreSQL 16 and
  Redis 7.0 binaries.
- Docker daemon present, but **Docker Hub is blocked**, so images could not be pulled. Compose
  was validated with `docker compose config` only.
- Prometheus/Loki/Tempo/Collector release binaries were downloaded, but **a sandbox safety
  check blocked running them**. Grafana has no GitHub release binary.
- **No Ollama and no `qwen3.5:4b`** here, so no live-model execution.
- No PowerShell here, so the `.ps1` scripts were not executed.
- Local PostgreSQL ran on port 55432 (5432 was occupied by an unrelated process). Services and
  backend ran natively with `OTEL_ENABLED=false`, except in the propagation test.

## Status (IMPLEMENTED / EXECUTION VERIFIED / PARTIALLY VERIFIED / NOT VERIFIED)

### Infrastructure
| Item | Status | Evidence |
|---|---|---|
| Docker Compose file | PARTIALLY VERIFIED | `docker compose config` valid; containers never started (images not pullable) |
| PostgreSQL (roles, DBs, least-privilege grant) | EXECUTION VERIFIED | init script run against local PG 16; read-only role denied other tables/columns and writes |
| Redis | EXECUTION VERIFIED | local Redis 7.0 used by services and tests |
| Prometheus / Loki / Tempo / Collector / Grafana | NOT VERIFIED | configs written; could not run here |

### Microservices
| Item | Status | Evidence |
|---|---|---|
| user/order/payment services, real HTTP + DB | EXECUTION VERIFIED | `tests/integration/test_services.py` (11 passed) |
| Redis Streams worker (group, ACK, pending, reclaim, MAXLEN) | EXECUTION VERIFIED | stream/ack/pending + pause→backlog→resume→drain tests |
| Idempotent payments, retries | EXECUTION VERIFIED | idempotency replay test |
| Services Docker image | NOT VERIFIED | `python:3.12-slim` not pullable |

### Observability
| Item | Status | Evidence |
|---|---|---|
| `/metrics` exposition, bounded labels | EXECUTION VERIFIED | integration tests parse real exposition text |
| Faults change metrics (pool, memory, backlog, latency) | PARTIALLY VERIFIED | verified at the `/metrics` level; not via a Prometheus server |
| OTLP trace + log export, HTTP + Redis propagation | PARTIALLY VERIFIED | `test_trace_propagation.py` (3 passed) decodes real OTLP protobuf from 4 service processes; Collector→Tempo/Loki ingestion not run |
| Loki search / Tempo search via agent tools | NOT VERIFIED | client code + Tempo OTLP JSON parsing unit-tested against documented formats only |
| Grafana dashboards with real data | NOT VERIFIED | JSON generated from the same metric names |

### AI agent
| Item | Status | Evidence |
|---|---|---|
| LangGraph state machine, bounded loop | EXECUTION VERIFIED | `test_agent_graph.py` (17) + real-DB runs via API |
| Tool registry, validation, rejection | EXECUTION VERIFIED | unit + agent tests |
| Evidence persistence, reports, reference validation | EXECUTION VERIFIED | API integration tests against PostgreSQL |
| Deterministic hypothesis verification | EXECUTION VERIFIED | 13 verification unit tests + 5 diagnosis tests on synthetic HTTP fixtures |
| Prompt-injection handling | EXECUTION VERIFIED | `test_prompt_injection_...` |
| Ollama integration code (ChatOllama, schema, retries, tool-call probe) | PARTIALLY VERIFIED | `test_llm_protocol.py` (6) against a protocol-level fake Ollama; real model never called |
| Qwen 3.5 4B live planning/hypotheses/narrative | NOT VERIFIED | `pytest -m ollama` skipped (no Ollama) |
| Honest model error handling | EXECUTION VERIFIED | 503 `llm_unavailable` from the live API; unreachable-Ollama graph test |
| Restart recovery | EXECUTION VERIFIED | manual `kill -9` mid-investigation → marked failed after restart, evidence kept |

### Fault scenarios
| Scenario | Fault mechanics | Full demo through telemetry + diagnosis |
|---|---|---|
| Payment latency | EXECUTION VERIFIED (API start/stop) | NOT VERIFIED |
| DB pool exhaustion | EXECUTION VERIFIED (timeouts, waits, 5xx) | NOT VERIFIED |
| Memory pressure (simulated) | EXECUTION VERIFIED (RSS up then released) | NOT VERIFIED |
| Queue backlog | EXECUTION VERIFIED (backlog + recovery) | PARTIALLY VERIFIED: full runner executed; telemetry/recovery checks correctly FAILED (no Prometheus); agent concluded queue_backlog@payment-worker at MEDIUM from real health evidence; cleanup verified |
| Deployment regression | EXECUTION VERIFIED (release switch, slow path, deployment + rollback records) | NOT VERIFIED |
| Cleanup / recovery mechanics | EXECUTION VERIFIED | fault TTL expiry, reset, post-run state checked |

### Frontend
| Item | Status | Evidence |
|---|---|---|
| 7 pages, build + typecheck | EXECUTION VERIFIED | `npm run build` (tsc + vite) |
| Controls (create, investigate, evidence drawer, report, scenario start/stop, service selection, settings) | EXECUTION VERIFIED | headless Chrome (Playwright) against the real backend; no page errors |
| Charts with real Prometheus data | NOT VERIFIED | no Prometheus; error/empty states verified |

### Quality
| Item | Status |
|---|---|
| Unit tests | EXECUTION VERIFIED (43) |
| Agent tests | EXECUTION VERIFIED (17 + 6 protocol) |
| Integration tests | EXECUTION VERIFIED where possible (24 passed; 5 observability-stack tests skipped) |
| Scenario tests | evaluator logic VERIFIED (9); the 5 live scenario runs skipped (no Prometheus) |
| End-to-end test | NOT VERIFIED (skipped: no Prometheus/Loki/Tempo) |
| Static checks | ruff clean (backend, services, tests, scripts); mypy clean (38 backend files) |
| Secrets | none hard-coded; `.env` git-ignored; `.env.example` uses placeholders |
| PowerShell scripts | NOT VERIFIED (no PowerShell here) |

## Final test run (this environment)
- `backend: pytest -m "not ollama"` → **66 passed**
- `backend: pytest -m ollama` → 1 passed (prompt-size check), **4 skipped** (Ollama not reachable)
- `repo: pytest -c tests/pytest.ini tests` → **33 passed, 11 skipped** (Prometheus not reachable)
- `frontend: npm run build` → success

## Key decisions
- The agent never sees raw telemetry text; prompts carry deterministic summaries and signals
  only, fenced as untrusted.
- Verification is deterministic (signals × independent primary sources × contradictions × time
  alignment). SYSTEM_CORRELATION is never counted as independent.
- Ollama `format` is sent but not trusted (ollama#14645); Pydantic validation plus bounded
  retries decide.
- Live mode returns 503 if Ollama or the model is missing; there is never a silent fallback.
  The mode is explicit and persisted per investigation.
- Investigations interrupted by a restart are marked failed; there is no mid-graph resume.
- Fault-control audit logs go to stdout only; expected diagnoses exist only in
  `tests/scenarios/fixtures`.
- FastAPI 0.168's native telemetry is explicitly disabled; the contrib OTel instrumentation is
  the single span source.
- The memory simulator uses anonymous `mmap` so freed memory really returns to the OS (a
  `bytearray` version failed the release test).

## Known issues / risks
- Loki label/metadata names (`service_name`, `severity_text`, `event`) follow Loki 3.x OTLP
  docs but have not been run against Loki. `LOKI_SEVERITY_LABEL` is configurable.
- Tempo `/api/v2/traces` and TraceQL query shapes are unverified against a server (a fallback
  to `/api/traces` exists).
- Image tags (`postgres:16.9-alpine`, `redis:7.4-alpine`, `grafana/grafana:12.0.2`, …) are
  pinned but were not pulled here.
- The deterministic thresholds are tuned for this synthetic system, not real traffic.

## Next task (on the Windows target)
1. Run `scripts\check_environment.ps1`, then `scripts\setup.ps1`.
2. Run `pytest -c tests\pytest.ini tests\integration\test_observability_stack.py` to confirm
   the Loki/Tempo query formats.
3. Run `pytest -m ollama` in `backend` to confirm live model behaviour.
4. Run `scripts\demo.ps1 -Scenario all -Mode deterministic_demo`, then `-Mode live`.
5. Record the actual results here.
