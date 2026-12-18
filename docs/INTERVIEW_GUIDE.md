# Interview guide — OpsLens

Each answer cites where it lives in the code. "Code:" paths are relative to the repo root.

---

## Agent engineering

### 1. Why is OpsLens an agent instead of a chatbot?
A chatbot answers from what you paste in. OpsLens *decides what to observe next*. The graph
plans tool calls, executes them against live systems, turns results into evidence with
machine-checkable signals, forms and verifies hypotheses, and (if gaps remain) plans another
round. The evidence for round 2 depends on round 1's results. For example, if traces show
payment-service dominating, the verifier suggests that service's pool and memory checks.
Code: `backend/app/agents/graph.py` (loop), `agents/verification.py::needs_more_evidence`.

### 2. Why LangGraph?
The problem is a typed state machine with one cycle and several hard exits. LangGraph gives
`StateGraph` with a Pydantic state (`InvestigationState`), conditional edges (route to `END` on
failure, loop on `needs_more_evidence`) and a recursion limit. Every node is a small async
function I can unit-test, and the LLM is confined to three nodes (plan, hypotheses, narrative).
Code: `agents/graph.py::build_graph`, `schemas/agent.py`.

### 3. How does dynamic tool selection work?
In live mode, `LLMPlanner` sends the incident, the service inventory with call edges, a compact
tool catalogue (`ToolSpec.llm_schema` reduces each input model to names, enums and types), the
calls already executed and an evidence digest. The model returns `LLMPlan.steps`. Each step is
validated against the registry in `validate_planned_tools`. In deterministic mode the same
graph uses rule-based plans. Code: `agents/planner.py`, `agents/prompts.py::plan_prompt`,
`diagnostics/registry.py`.

### 4. How is agent state maintained?
In-graph: `InvestigationState`. Lists such as `executed_tools` and `collected_evidence` are
replaced, not mutated, by node return values. Durably: `DBRecorder` writes every node and tool
event, every evidence item (as it is collected), the current hypotheses (after each
verification) and the final report. The UI and SSE read the database, so state survives page
reloads. Code: `agents/recorder.py`, `agents/runner.py`.

### 5. How are infinite loops prevented?
There are four independent bounds:
- `AGENT_MAX_ROUNDS` (3);
- `AGENT_MAX_TOOL_CALLS` (12), counted on every executed call including initial context;
- `AGENT_MAX_STEPS_PER_ROUND` (6);
- LangGraph `recursion_limit=80`.

Beyond those, the loop only continues while *unexecuted* useful checks exist. Coverage is
computed by set inclusion of atomic facts (`call_atoms`). Tests:
`test_tool_call_budget_and_round_limit_are_enforced` and
`test_loop_terminates_after_max_rounds`.

### 6. How are arguments validated?
Every tool has a strict Pydantic input model with `extra="forbid"`, `Literal` service IDs,
`StrEnum` metrics and patterns, numeric ranges, and a cross-field validator that rejects metrics
a service doesn't export. The registry returns a human-readable reason, persisted as a
`tool_rejected` event. Arguments are then normalised (`model_dump(exclude_none=True)`) before
execution. Code: `diagnostics/tools.py` (`MetricsArgs`, `LogArgs` …),
`registry.py::validate`; tests: `test_tool_argument_validation`.

### 7. How are malformed model responses handled?
`OllamaLLM.generate` sends the JSON schema as Ollama `format`, but does not trust it.
`extract_json` strips fences and `<think>` blocks, `schema.model_validate_json` validates, and
on failure the validation errors are fed back and the call retried, up to `LLM_RETRIES`.
After that `LLMOutputError` fails the node, and therefore the investigation, visibly. Tested
at protocol level against a fake Ollama server: `test_malformed_output_is_retried_with_feedback`,
`test_retries_are_bounded`.

### 8. How is prompt injection prevented?
In three layers.
- **The model never sees raw telemetry.** Prompts contain only deterministic summaries built
  from allowlisted fields (event names, counts, versions) and signal names. Log messages and
  deployment summaries are stored for humans only. Instruction-like summaries are withheld, and
  the digest is fenced as untrusted data.
- **Even a manipulated model can only name allowlisted read-only tools** with validated
  arguments.
- **Verification ignores model wording.** Test:
  `test_prompt_injection_in_telemetry_never_reaches_the_model_and_cannot_add_tools`.

### 9. How is evidence distinguished from a hypothesis?
Evidence is an observation persisted with provenance: source type, query/reference, window,
server-generated ID and deterministic signals (`schemas/evidence.py`). A hypothesis is a
claim (category + service) that *references* evidence IDs. Its status and verification are
recomputed from the evidence each round (`verification.py::verify`). Unknown IDs cited by the
model are dropped.

### 10. Why deterministic verification alongside an LLM?
A 4B model is unreliable at arithmetic and prone to confident wording. Verification is
therefore deterministic and auditable:
- signals must be for the same service;
- they must come from primary sources;
- their window must overlap the incident;
- at least two independent strong source types are needed for HIGH;
- contradictions downgrade or reject;
- duplicate observations from one source count once;
- correlation-derived evidence never counts.

The LLM adds planning breadth and readable narrative; code decides truth. Tests: the
verification section of `backend/tests/test_units.py` and
`test_model_cannot_invent_evidence_or_upgrade_verification`.

## Local inference

### 11. Why use a local model?
There are no API costs, data stays on the laptop (telemetry can contain sensitive information),
it works offline, and it's a realistic constraint that forces good engineering: small prompts,
validation, and deterministic responsibilities. `Settings.only_local_provider` rejects any
provider other than `ollama`.

### 12. How does FastAPI communicate with Ollama?
FastAPI and Ollama both run natively on Windows. `OllamaLLM` wraps LangChain's `ChatOllama`
(langchain-ollama 1.2.0 → `ollama` Python client → HTTP `POST /api/chat` on
`127.0.0.1:11434`). It passes `num_ctx`, `temperature=0`, `reasoning` (Qwen thinking on/off),
`keep_alive` and a timeout. Status uses `/api/version` and `/api/tags`. A process-wide
semaphore allows one model call at a time. Code: `agents/llm.py`.

### 13. What limitations does a 4B model introduce?
- Weaker multi-step reasoning.
- Occasional invalid JSON or argument names.
- Plans that may repeat or miss checks.
- Limited context (8192 tokens configured).

Mitigations: compact prompts, an enum-heavy tool description, duplicate rejection,
verifier-generated missing-evidence hints, deterministic analysis/verification/root-cause
selection, and narrative-only report generation.

### 14. How is inference latency managed?
- One model, `keep_alive=10m` so it stays in VRAM, thinking off by default, `temperature=0`.
- At most about 4–6 calls per investigation (1 plan per round, 1 hypothesis call per round,
  1 narrative).
- Prompts bounded (digest ≤ 28 items, 220 characters each).
- Tools run concurrently while the LLM is idle.
- A per-call timeout (`OLLAMA_TIMEOUT_SECONDS`).

### 15. How is tool-calling reliability tested?
At three levels:
- **Deterministic fake model** (`ScriptedLLM`) to test validation and rejection paths.
- **Protocol-level fake Ollama server** (httpx `MockTransport`, NDJSON streaming), which runs
  the real langchain-ollama code and asserts the request carries the schema, `num_ctx` and
  `think`.
- **Real-model tests** marked `@pytest.mark.ollama` (`backend/tests/test_ollama_live.py`) plus
  `POST /llm/health-check`. These check basic inference, structured output, native
  `bind_tools` calling, and planning whose steps are validated by the real registry.

## Backend

### 16. How do the microservices communicate?
Synchronous HTTP (httpx, pooled clients with timeouts) runs order → user and order → payment.
Asynchronous Redis Streams runs payment → worker. All four use PostgreSQL via SQLAlchemy async
with asyncpg. Code: `services/opslens_services/*/app.py`.

### 17. How does request correlation work?
- `RequestIdMiddleware` accepts or creates `X-Request-ID`, stores it in a contextvar, echoes it
  in the response and forwards it on outgoing httpx calls via an event hook.
- Trace context uses W3C `traceparent` from OpenTelemetry. HTTPX instrumentation injects it on
  HTTP calls, and `propagate.inject` stores it in the stream message.
- Every log line carries `request_id`, `trace_id` and `span_id`.

Code: `common/runtime.py`, `common/logs.py`; verified by `test_trace_propagation.py`.

### 18. What happens when a downstream service fails?
- **User lookup**: retried up to 3 attempts on connect errors and timeouts, then 503 +
  `retry_exhausted`.
- **Payment POST**: retried once only on *connection* errors, which is safe thanks to the
  `Idempotency-Key` and a unique key in PostgreSQL. Timeouts are never retried and become 504.
  A 5xx becomes 502 and the order is marked `payment_failed`.
- **Pool exhaustion**: 503 `db_pool_timeout`.

Each case logs a distinct event the agent can search for.

### 19. Why Redis Streams?
They provide durable append-only messaging with consumer groups, explicit acknowledgement, a
pending entries list for crash recovery, and built-in lag inspection (`XINFO GROUPS lag`). That
covers what a settlement queue needs without adding Kafka/RabbitMQ to a laptop.
`MAXLEN ~ 10000` bounds growth.

### 20. How are acknowledgments and pending messages handled?
The worker reads with `XREADGROUP … '>'`, updates the payment, then `XACK`s. Failures leave
the entry pending. Every 10 s `XAUTOCLAIM` reclaims entries idle for 30 s or more. Entries
delivered 5 or more times are copied to `payments:settlement:dlq` and acknowledged.
`backlog_monitor` exports XLEN, pending, lag and oldest-unprocessed age. Code:
`payment_worker/app.py`; tests: pause → backlog → resume → drain in
`tests/integration/test_services.py`.

## Observability

### 21. What are metrics, logs and traces?
- **Metrics** are cheap aggregated numbers over time (Prometheus) that tell you *that* and
  *how much* something changed.
- **Logs** are discrete events with context (Loki) that tell you *what happened*.
- **Traces** are causally linked spans across services (Tempo) that tell you *where the time
  went*.

The agent combines them; independence across them is what earns a HIGH verification.

### 22. How does Prometheus scrape metrics?
It pulls `/metrics` from each service every 5 s (`infrastructure/prometheus/prometheus.yml`,
job = service name). Services use `prometheus_client` with bounded labels; histograms support
`histogram_quantile`.

### 23. How does Loki ingest logs?
Services emit OTel log records (`opentelemetry.logs` API, `BatchLogRecordProcessor`, OTLP/HTTP)
to the Collector, whose `otlphttp/loki` exporter posts to Loki's native `/otlp` endpoint.
`service.name` becomes the `service_name` label and attributes become structured metadata.
Docker stdout is not used.

### 24. How does Tempo help with latency investigations?
TraceQL finds slow server spans for the affected service. The agent fetches a few traces and
computes **exclusive time** per service and operation (duration minus the union of child
intervals). That attributes checkout latency to the service and operation that actually spent
it (for example `payment.provider.authorize`), and also reveals N+1 DB fan-out and pool waits.
Code: `diagnostics/analysis.py::analyze_trace`.

### 25. What is trace context propagation?
It carries trace ID and parent span ID across process boundaries so that spans join one trace.
Over HTTP it travels in the `traceparent` header; over Redis it travels in message fields, and
the worker extracts it and starts a CONSUMER span as a child. The test asserts that the
worker's `payment.settle` parent is a payment-service span.

### 26. How is database pool contention identified?
Four independent angles:
- **Prometheus**: `db_pool_checked_out / capacity` (1-minute peak) ≥ 80 % and connection-wait
  p95 ≥ 100 ms;
- **Loki**: `db_pool_timeout` events;
- **Tempo**: `db.connection.acquire` spans carrying significant time;
- **contradiction check**: utilisation below 60 % rejects the hypothesis.

Code: `common/db.py::acquire` (metric + span), `analysis.py` thresholds, and the
`verification.py` rule.

### 27. How is deployment history correlated with incidents?
The read-only tool selects deployments in `[start − lookback, end]`. Those within
`[start − 30 min, start + 5 min]` produce a strong `deployment_preceded_incident` signal;
services without one get `no_recent_deployment` (a contradiction). `deployment_regression`
requires that strong correlation plus regression evidence for the same service. The report
always states correlation ≠ causation.

## Reliability and architecture

### 28. What happens when an observability service is unavailable?
The tool fails with a typed `TelemetryBackendError`. The failure is recorded as a failed
execution (not as evidence) and listed under the report's remaining uncertainty. The
investigation continues with what remains, and may honestly conclude *"Insufficient evidence
to determine the root cause."* Dashboard endpoints return 503 `prometheus_unavailable`, and the
UI shows an error state instead of fake numbers. Test:
`test_failed_tools_are_recorded_and_investigation_completes`.

### 29. How are diagnostic query costs bounded?
- Fixed templates (no free-form queries).
- Windows ≤ 180 minutes plus a baseline ≤ 30 minutes.
- At most about 120 points per range query (dynamic step).
- Loki limit 200 lines.
- Tempo: at most 20 search results and 5 fetched traces.
- At most 12 tool calls per investigation; one investigation at a time by default.
- Results size-capped before storage (`registry.py::_bound`).
- A 5 s Redis cache for dashboard metrics.

### 30. How are destructive agent operations prevented?
By construction. The registry has seven read-only tools (permissions are all `read:*`). The
database tool uses a role that can only read six columns of one table and is forced read-only.
The fault and remediation APIs are not tools. The model output schema has no field that can
express a command.

### 31. How would the system scale?
- Move investigations from in-process asyncio tasks to a durable queue with worker processes;
  the partial unique index already guarantees one active investigation per incident across
  instances.
- Stateless API replicas behind a load balancer.
- Rate-limit diagnostic queries per backend and add result caching.
- Run more model replicas or a larger model on a GPU server via the same Ollama API.
- On the shop side, scale consumers horizontally (consumer groups already distribute work).

### 32. What are its biggest limitations?
The static service catalogue, a small set of failure signatures, synthetic traffic, and a small
model whose plans are less efficient than the rules. Diagnoses are probable causes with
qualitative confidence, and correlation-based deployment analysis can't prove causation. Live
LLM behaviour and the full observability stack were not executed in the environment where the
code was built (see `docs/BUILD_STATE.md`).

### 33. How would it be adapted for real production infrastructure?
- Replace the catalogue with discovered topology (Tempo service graphs or a service mesh).
- Map real metric and log conventions into the template and signal layer (the only place that
  knows metric names).
- Add authentication and authorisation, multi-tenancy and audit retention.
- Strip fault injection from builds.
- Build an evaluation set of historical incidents to tune thresholds.
- Integrate change management (CI/CD deploy events) and ticketing as additional read-only tools.
