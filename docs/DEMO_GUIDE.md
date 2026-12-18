# Demo guide

Prerequisites: stack running (`scripts\setup.ps1`), backend and frontend started. `.env` must
have `FAULT_INJECTION_ENABLED=true` and a `FAULT_ADMIN_TOKEN` (the same file feeds the
services and the backend). Use `AGENT_MODE=live` with Ollama, or pass `-Mode deterministic_demo`.

**Ways to run a scenario**
- UI: *Demo scenarios → Run complete demo* (or *Start fault* / *Stop* / *Reset* for manual control).
- PowerShell: `scripts\demo.ps1 -Scenario <id|all> [-Mode live|deterministic_demo]`
- Linux/WSL: `scripts/demo.sh <id|all> [mode]`
- Python: `python scripts\run_scenario.py --scenario <id> [--mode live]`

**Complete demo flow** (`ScenarioManager._demo`, all through real APIs):
1. baseline traffic (60 s);
2. fault on (TTL = fault window + 300 s);
3. fault traffic (90 s);
4. telemetry checks against Prometheus;
5. incident created with window = fault start → now;
6. agent investigation;
7. fault off;
8. recovery traffic (75 s);
9. recovery checks.

A run is **completed** only if every telemetry check, every recovery check and the
investigation succeed. Diagnosis correctness is judged separately and independently by
`run_scenario.py` / `tests/scenarios` against `tests/scenarios/fixtures/expected_diagnoses.json`,
which the agent cannot read. Expect about 4–6 minutes per scenario in live mode on the target
laptop.

> The values below are the **expected** observations defined by the design. They are not
> recorded results. Actual results appear in the run's observations and in docs/BUILD_STATE.md.

## 1. Payment latency regression (`payment-latency`)
- **Fault**: payment-service `provider_latency` (1500 ± 300 ms inside `payment.provider.authorize`).
- **Expected observations**: payment-service and order-service p95 rise to ≥ 2× baseline (Prometheus);
  slow traces dominated by `payment.provider.authorize` (Tempo); `provider_authorization_slow`
  WARN events (Loki).
- **Investigation flow**: order metrics → downstream metrics (payment elevated, user normal) →
  slow order traces (payment dominant) → deployments (none) → logs → follow-up checks of
  payment pool, memory and logs.
- **Expected report**: `service_latency_regression @ payment-service`; deployment hypothesis rejected.

## 2. Database connection pool exhaustion (`db-pool-exhaustion`)
- **Fault**: payment-service `db_hold` (0.8 s `pg_sleep` inside the payment transaction) at 9 rps
  on a 5-connection pool with a 2 s acquisition timeout.
- **Expected observations**: pool utilisation > 80 %, connection-wait p95 > 100 ms,
  `db_pool_timeout` errors, 503/502 responses, `db.connection.acquire` spans in traces.
- **Expected report**: `db_pool_contention @ payment-service`.

## 3. Memory pressure, SIMULATED (`memory-pressure`)
- **Fault**: order-service allocates about 320 MB of page-touched anonymous memory
  (hard cap 1024 MB) plus a GIL-holding churn thread. Released on stop/expiry (`mmap.close`).
- **Expected observations**: RSS ≥ 1.5× baseline; `memory_high_watermark` WARN events
  (threshold 300 MB); possibly mild latency increase.
- **Expected report**: `memory_pressure @ order-service`, labelled simulated.

## 4. Redis queue backlog (`queue-backlog`)
- **Fault**: payment-worker consumer paused while payments keep being produced.
- **Expected observations**: consumer lag > 50, oldest unprocessed message > 30 s;
  `worker_paused` / `settlement_backlog_growing` logs; worker `/health` reports
  `consumer.state=paused`.
- **Recovery**: on stop the worker resumes and lag/pending drain to 0 (also covered by
  `tests/integration/test_services.py`).
- **Expected report**: `queue_backlog @ payment-worker`.

## 5. Deployment-associated regression (`deployment-regression`)
- **Fault**: records a `payment-service 2.5.0` deployment and switches the running release to
  2.5.0. Its per-rule fraud screening runs 8 sequential DB queries per payment (N+1). Stop
  records a rollback to 2.4.1.
- **Expected observations**: payment p95 ≥ 2× baseline; traces show about 8 DB spans per
  payment (`fraud.rule.evaluate`); logs carry `version=2.5.0`.
- **Expected report**: `deployment_regression @ payment-service`. It must state that this is a
  **correlation, not proven causation**, and suggest rollback or canary confirmation.

## Cleanup

- Stop or reset from the UI or API.
- `scripts\stop.ps1` clears all faults, verifies that none remain and stops the containers
  (data is kept). `-ResetData` deletes the volumes after a typed confirmation.
- Faults also self-expire inside each service.
