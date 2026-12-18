# Agent design

## Why an agent (and not a chatbot)

An incident rarely announces its cause. The useful next query depends on what the previous
one returned. If checkout is slow, the agent first checks whether a downstream service is slow,
then which operation dominates the traces, then whether that service's pool is saturated or a
deploy happened. OpsLens implements this as a **loop of plan → execute → evaluate**: the agent
selects tools, reads their structured results, and plans again. It never receives a dump of
logs to summarise.

## Why LangGraph

The investigation is a **state machine with a cycle and hard exits**. LangGraph gives typed
state (`InvestigationState`, Pydantic), explicit nodes and conditional edges, and a recursion
limit. Each node is a plain async function (`backend/app/agents/graph.py`), so the deterministic
parts are testable in isolation and the LLM is confined to well-defined nodes.

## State schema (`app/schemas/agent.py::InvestigationState`)

`incident_id, incident_description, affected_service, severity, start_time, end_time,
investigation_round, investigation_plan, executed_tools, collected_evidence,
candidate_hypotheses, rejected_hypotheses, verified_hypotheses, final_report,
execution_status`, plus bookkeeping (`tool_calls_used`, `staged_evidence`, `deferred_calls`,
`needs_more_evidence`, `error`). Only plain data lives in state; clients are injected through
`AgentDeps`.

## Planning

- **Live**: `LLMPlanner` sends a compact prompt (`agents/prompts.py`). It contains the incident,
  the service inventory with call edges, a compact tool catalogue (names, enums, types), the
  calls already executed, an evidence digest and missing-evidence hints. The model returns
  `LLMPlan` (tool_name, arguments, reason, expected_value, related_hypothesis).
- **Deterministic demo**: `DeterministicPlanner`. Round 1 queries the affected service's
  metrics, each downstream service's metrics, slow traces (HTTP services), deployments and
  logs. Follow-up rounds take the verifier's missing-evidence suggestions, then correlate.

## Tool execution and validation

`validate_planned_tools` checks every planned call against the **registry**
(`diagnostics/registry.py`):
- The tool must be allowlisted.
- Arguments must match a strict Pydantic model (`extra="forbid"`, enums, ranges,
  service-metric capability).
- Calls whose atomic facts were already covered are rejected as duplicates.
- Budget and per-round caps are applied.

Rejections are persisted as `tool_rejected` events with the reason. Accepted calls run
concurrently (default 3), each with a timeout, and the evidence they return is size-bounded.
Tool failures are recorded as failed executions, never as evidence.

## Evidence collection

Each tool returns `EvidenceDraft`s with a deterministic **summary**, **relevant fields** and
**signals** (`schemas/evidence.py::SignalKind`, for example `latency_elevated:payment-service:strong`).
All threshold logic lives in `diagnostics/analysis.py`. `collect_evidence` persists drafts with
server-generated IDs (`ev_` + 8 hex characters), so the model cannot mint IDs.

## Hypotheses and verification

- Hypotheses come from two sources, both labelled in the UI: **rule-derived** (from signals,
  always) and **model-proposed** (live mode). Model output is validated: unknown services are
  dropped and cited IDs that don't exist are removed (both are recorded as events).
- `verification.py::verify` computes the category deterministically:
  - support = matching signals for the *same service* from **primary** sources (Prometheus,
    Loki, Tempo, Deployment, Health) whose window overlaps the incident;
  - HIGH = strong support from ≥ 2 independent source types and no contradiction;
  - MEDIUM = one strong source or ≥ 2 weak sources;
  - LOW = weak support or support with a strong contradiction;
  - UNVERIFIED = no support;
  - several observations from the same source type count **once**;
  - `SYSTEM_CORRELATION` never counts as independent;
  - `deployment_regression` requires a strong deployment correlation and is always reported
    as correlation, not proven causation.
- Root-cause selection ranks verified hypotheses by verification level, then specificity (a
  mechanism such as pool contention beats generic latency regression), then the number of
  independent sources, then dominance in traces.

## Bounded loop

`verify_hypotheses` decides deterministically whether to continue:
- It stops when the round limit or tool budget is reached.
- It stops when a specific mechanism is verified HIGH.
- Otherwise it continues only if useful, **not yet executed** checks exist. These are ordered
  as: unconfirmed specific mechanisms, then mechanism probes for the focus service (pool,
  memory, deployment), then generic checks.

Limits are enforced in code (`AGENT_MAX_ROUNDS`, `AGENT_MAX_TOOL_CALLS`,
`AGENT_MAX_STEPS_PER_ROUND`, `AGENT_TOOL_TIMEOUT_SECONDS`, and a recursion limit of 80).

## Report

`report_generator.py` builds all 18 sections from state. The verdict, verification category
and evidence lists are deterministic. In live mode the model writes only the narrative (title,
summary, remediation, verification steps, uncertainty), and the prompt tells it not to change
the decision. `validate_report` removes unknown references. A root cause without any
primary-source reference is downgraded to *"Insufficient evidence to determine the root cause."*

## Security

The LLM has **no** shell, Python, SQL, filesystem, Docker, HTTP or write capability. It can
only name a registered read-only tool. The deployment tool uses a read-only database role. The
fault APIs are not tools, so the agent cannot inject faults or remediate.

**Prompt injection**: telemetry text (log lines, deployment summaries) is stored for humans but
never placed in a prompt. Prompts contain only deterministic summaries built from allowlisted
fields and signal names. Instruction-like summaries are withheld, and the digest is fenced as
untrusted. A model output requesting a non-allowlisted tool is rejected by validation anyway
(tested in `tests/test_agent_graph.py`).

## Failure handling

- **Ollama unreachable or model missing**: `POST /investigate` returns 503 with a hint, and
  live mode never falls back.
- **Model fails mid-run**: the node fails, the investigation is marked failed with the error,
  and evidence collected so far stays persisted.
- **Malformed model output**: bounded retries with the validation error fed back
  (`LLM_RETRIES`).
- **Tool failures**: recorded and surfaced in the report's uncertainty section.
- **Backend restart**: running investigations are marked failed ("interrupted by backend
  restart"). Completed results persist.

## Model limitations (Qwen 3.5 4B)

It is small. OpsLens therefore keeps arithmetic, thresholds, correlation and verification in
code, keeps prompts short (a plan prompt is roughly 1.5–3k tokens), and validates every
decision. Known Ollama issue #14645: with Qwen 3.5 and thinking disabled, the JSON-schema
`format` constraint may be ignored, so local Pydantic validation is the source of truth.
`OLLAMA_THINK=true` may improve plan quality at a noticeable latency cost.
