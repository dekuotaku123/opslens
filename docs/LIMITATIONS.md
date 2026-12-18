# Limitations

**OpsLens is a demonstration and learning project. It is not production-ready.**

## What it detects
Latency regressions localised to a service/operation, DB connection-pool contention, abnormal
memory growth, Redis Stream consumer backlog, failing/unhealthy dependencies, and temporal
correlation between deployments and regressions in the **synthetic system it ships with**.

## What it cannot detect (today)
- Faults without a signal family it understands (e.g. CPU saturation as a cause, network
  partitions, DNS, certificate expiry, noisy neighbours, data-correctness bugs, slow-burn leaks
  beyond the window, cascading retries across many hops).
- Causes outside the configured service catalogue; the dependency graph is static config.
- Anything requiring reading code diffs - deployment correlation is temporal only.
- Multi-cause incidents are reported as one primary cause plus alternatives, not a causal chain.

## What is simulated
- The payment provider (sleep inside `payment.provider.authorize`); fraud-rule cost (`pg_sleep`).
- Memory pressure (anonymous mmap + churn thread) - labelled SIMULATED everywhere.
- "Deployments" for scenario 5 switch a release flag at runtime and write a deployment record;
  no container is rebuilt.
- Traffic is synthetic and low volume (≤ 30 rps).

## Local model limitations
- Qwen 3.5 4B can produce invalid JSON, wrong argument names or shallow plans; OpsLens validates
  everything and retries a bounded number of times, but live plans may be less efficient than the
  deterministic planner. The verdict never depends on model wording.
- Ollama may ignore the JSON-schema `format` with thinking disabled (ollama#14645).
- Latency: each LLM call takes seconds (GPU) to tens of seconds (CPU); a live investigation makes
  ~4-6 calls.
- Live-model behaviour was **not** executed in the build environment (no Ollama there) - see
  docs/BUILD_STATE.md.

## Requires human verification
Every root cause (it is a *probable* cause with a qualitative verification category), every
remediation recommendation (OpsLens never applies changes), and every deployment correlation
(correlation ≠ causation).

## Production deployment would require
- AuthN/AuthZ on the API and UI (none today), TLS, secrets management (no `.env`), audit retention.
- Removal of fault-injection code paths from production builds (already disabled unless
  `ENVIRONMENT=development` + flag + token, but should not ship at all).
- Service discovery / topology from real sources (service mesh, Tempo service graphs) instead
  of a static catalogue; multi-tenant label handling; query cost limits per tenant.
- HA PostgreSQL/Redis, durable investigation queue (instead of in-process asyncio tasks),
  horizontal backend scaling with a distributed lock for duplicate protection (the partial
  unique index already enforces it at the DB level).
- Evaluation harness with many recorded real incidents to measure precision/recall of diagnoses.
- Rate limiting and caching of diagnostic queries against shared observability backends.
