# OpsLens — Agentic Production Incident Investigation (local LLM)

OpsLens is a locally runnable incident-investigation platform. A bounded, tool-using
**LangGraph agent** driven by a **local Qwen 3.5 4B model in Ollama** investigates
incidents in a small, realistically instrumented microservice system. It selects allowlisted
read-only diagnostic tools, collects evidence from **Prometheus, Loki, Tempo**, deployment
history and service health, then forms hypotheses. **Deterministic code verifies** those
hypotheses against the evidence, and the agent writes an evidence-referenced incident report.

No paid APIs, no cloud inference, no hosted monitoring. **Not production-ready** — see
[docs/LIMITATIONS.md](docs/LIMITATIONS.md).

> Verification status of every component is tracked in [docs/BUILD_STATE.md](docs/BUILD_STATE.md).
> Read it before relying on any integration.

## Problem

When checkout latency jumps from ~200 ms to seconds, engineers hop between dashboards, logs,
traces and deploy history to find *why*. OpsLens automates that loop: an agent decides what to
look at next based on the evidence it already has. It is a tool-using investigator, not a
chatbot that summarises pasted logs.

## Features

- **Real microservices**: order → user (HTTP), order → payment (HTTP, idempotency key),
  payment → PostgreSQL and a Redis Stream → settlement worker (consumer group, ACK, reclaim, DLQ).
- **Real telemetry**: Prometheus metrics on every service (bounded labels), JSON logs mirrored
  over OTLP to Loki, and OpenTelemetry traces with context propagated through HTTP *and* Redis
  messages, exported to Tempo.
- **LangGraph agent**: typed state, 13 nodes, a bounded investigation loop (3 rounds / 12 tool
  calls by default), per-tool timeouts and result-size limits.
- **Seven allowlisted tools**: dependency graph, Prometheus templates (no free-form PromQL),
  Loki event search, Tempo slow/error trace analysis, deployment history (read-only DB role),
  service health, and evidence correlation.
- **Deterministic verification**: HIGH / MEDIUM / LOW / UNVERIFIED, computed from independent
  primary sources, contradictions and time alignment. The model's wording can never upgrade a
  verdict, and invented evidence IDs are rejected.
- **Prompt-injection resistance**: telemetry text never reaches the model. The model sees
  deterministic summaries and signal names, fenced as untrusted data.
- **Five recoverable fault scenarios**: payment latency, DB pool exhaustion, simulated memory
  pressure, Redis queue backlog and a deployment-associated regression. Each also has a
  complete demo runner that verifies telemetry, diagnosis and recovery.
- **Two explicit modes**: `live` (local LLM) and `deterministic_demo` (rules instead of the LLM,
  with the same real telemetry). Live mode never silently falls back.
- **Dashboard**: React/TypeScript dashboard with seven pages, including a live investigation
  workspace over SSE and an evidence inspector.

## Architecture

```mermaid
flowchart LR
  subgraph Windows host
    FE[React dashboard :5173] -->|/api proxy| BE[OpsLens backend FastAPI :8000]
    BE -->|ChatOllama| OL[Ollama qwen3.5:4b :11434]
  end
  subgraph Docker Compose
    OS[order-service :8102] --> US[user-service :8101]
    OS --> PS[payment-service :8103]
    PS --> PG[(PostgreSQL)]
    OS --> PG
    US --> PG
    PS -->|XADD| RS[(Redis Stream)]
    RS --> PW[payment-worker :8104]
    PW --> PG
    OS & US & PS & PW -->|OTLP traces+logs| OC[OTel Collector]
    OC --> TE[Tempo]
    OC --> LO[Loki]
    PR[Prometheus] -->|scrape /metrics| OS & US & PS & PW
    GR[Grafana optional]
  end
  BE -->|templates| PR
  BE -->|LogQL| LO
  BE -->|TraceQL| TE
  BE -->|read-only role| PG
  BE -->|dev-only fault API| OS & PS & PW
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · agent: [docs/AGENT_DESIGN.md](docs/AGENT_DESIGN.md)
· telemetry: [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) · DB: [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md)
· API: [docs/API.md](docs/API.md)

## Technology stack

| Area | Versions (pinned) |
|---|---|
| AI | Ollama (local), `qwen3.5:4b`, LangGraph 1.3.3, langchain-core 1.9.4, langchain-ollama 1.2.0, Pydantic 2.14 |
| Backend | Python 3.12, FastAPI 0.168, SQLAlchemy 2.1 (asyncpg), Alembic 1.20, HTTPX 0.29, redis-py 8.2 |
| Observability | Prometheus v3.5.0, Loki 3.5.0, Tempo 2.8.0, OTel Collector contrib 0.128.0, Grafana 12.0.2, OTel Python SDK 1.46.1 |
| Frontend | React 19.3, TypeScript 5.9, Vite 8.4, Tailwind 4.3, Recharts 3.11, @xyflow/react 12.12, lucide-react |
| Infra | Docker Compose, PostgreSQL 16.9, Redis 7.4 |

## Installation (Windows 11)

Prerequisites: Python 3.12 (`py -3.12`), Docker Desktop, Node.js 20+ with npm, Git, and
Ollama for Windows.

```powershell
git clone <your-repo-url> opslens; cd opslens
copy .env.example .env          # then edit .env: replace EVERY change-me value
powershell -ExecutionPolicy Bypass -File scripts\check_environment.ps1
```

### Ollama setup

Ollama for Windows normally runs as a background app or service. Don't start a second
server. Check it:

```powershell
ollama --version
ollama list            # must contain qwen3.5:4b
ollama pull qwen3.5:4b # only if missing (~3.4 GB)
```

OpsLens talks to `http://127.0.0.1:11434` and never exposes Ollama publicly. It doesn't
download any other model and doesn't change your model-storage directory.

### Environment configuration

All settings live in `.env` (template: `.env.example`). The important ones:

| Variable | Default | Meaning |
|---|---|---|
| `AGENT_MODE` | `live` | `live` = local LLM participates; `deterministic_demo` = rules, no LLM |
| `OLLAMA_MODEL` | `qwen3.5:4b` | model name (never hard-coded elsewhere) |
| `OLLAMA_NUM_CTX` / `OLLAMA_TEMPERATURE` / `OLLAMA_TIMEOUT_SECONDS` | 8192 / 0 / 120 | model options |
| `OLLAMA_THINK` | `false` | Qwen thinking mode (slower; outputs are schema-validated either way) |
| `LLM_RETRIES` | 2 | bounded retries for malformed structured output |
| `AGENT_MAX_ROUNDS` / `AGENT_MAX_TOOL_CALLS` | 3 / 12 | hard loop limits |
| `FAULT_INJECTION_ENABLED` + `FAULT_ADMIN_TOKEN` | off | required for the demo scenarios (development only) |

## Startup

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1   # compose up, venv, migrations, seed, npm ci

# terminal 1 - backend
cd backend; .\.venv\Scripts\Activate.ps1; uvicorn app.main:app --reload

# terminal 2 - frontend
cd frontend; npm run dev        # http://127.0.0.1:5173
```

Optional Grafana dashboards: `docker compose --profile grafana up -d` → http://127.0.0.1:3000.

## Demonstration

1. Open **Demo scenarios** and click **Run complete demo** on *Payment latency regression*.
   The runner sends baseline traffic, injects the fault and checks that Prometheus actually
   changed. It then creates an incident, runs the agent, stops the fault and checks recovery.
2. Follow the agent live in the **Investigation workspace**: tool calls, evidence, hypotheses,
   verification and the timeline.
3. Read the **Incident report**: root cause, verification category, supporting and
   contradicting evidence, traces, logs and remediation (for human review).

Or from PowerShell: `scripts\demo.ps1 -Scenario all -Mode live`. Every scenario is
described in [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md).

## API

OpenAPI UI: http://127.0.0.1:8000/docs. Summary: [docs/API.md](docs/API.md).

## Testing

```powershell
cd backend; .\.venv\Scripts\Activate.ps1
pytest -m "not ollama"                 # unit + agent + protocol tests (no services needed)
pytest -m ollama                       # REAL local-model tests (Ollama + model required)
cd ..; pip install -e services          # once, for the propagation test
$env:FAULT_ADMIN_TOKEN="<same as .env>"; $env:SHOP_DATABASE_URL="postgresql+asyncpg://shop_app:<pw>@127.0.0.1:5432/shop"
pytest -c tests\pytest.ini tests        # integration, observability, scenarios, end-to-end
cd frontend; npm run build              # typecheck + production build
```

Tests that need a component which is not running **skip with a reason**. They never pass
falsely. The results recorded so far are in [docs/BUILD_STATE.md](docs/BUILD_STATE.md).

## Troubleshooting & limitations

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and [docs/LIMITATIONS.md](docs/LIMITATIONS.md).
Interview preparation: [docs/INTERVIEW_GUIDE.md](docs/INTERVIEW_GUIDE.md).

## License

MIT — see [LICENSE](LICENSE).
