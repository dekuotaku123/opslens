"""Five bounded, recoverable fault scenarios driven through the services' real
development-only admin APIs, plus the complete end-to-end demo runner.

Expected *diagnoses* are deliberately NOT defined here: they live only in
tests/scenarios/fixtures (never reachable by the agent). This module defines the
fault, the traffic, and the expected *telemetry observations* used to verify
that the fault really happened.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select, update

from app.agents.runner import InvestigationService
from app.core.config import AgentMode, Settings
from app.core.errors import APIError
from app.database import models as m
from app.database.session import Database
from app.diagnostics import analysis
from app.diagnostics.clients import PrometheusClient
from app.diagnostics.metric_templates import MetricName, render
from app.services import traffic

log = logging.getLogger("opslens.scenarios")

# p95/rate templates use a 1m range window and Prometheus scrapes every 5 s. After a fault
# is removed, the metric keeps reporting faulty values for this long; a demo baseline
# measured inside that window would be contaminated by the previous fault.
METRIC_SETTLE_SECONDS = 70


@dataclass(frozen=True)
class FaultAction:
    service: str
    fault: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ObservationCheck:
    description: str
    service: str
    metric: MetricName
    rule: Literal["ratio_at_least", "above"]
    threshold: float


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    description: str
    faults: tuple[FaultAction, ...]
    incident_title: str
    incident_description: str
    affected_service: str
    severity: str
    expected_observations: tuple[ObservationCheck, ...]
    test_procedure: str
    traffic_rps: float = 5.0
    traffic_concurrency: int = 12
    default_duration_s: int = 300
    deployment: dict[str, str] | None = None
    simulated_label: str | None = None


M = MetricName
SCENARIOS: dict[str, Scenario] = {s.id: s for s in (
    Scenario(
        id="payment-latency", name="Payment latency regression",
        description="Adds ~1.5 s (+/-0.3 s) to Payment Service's provider-authorisation step.",
        faults=(FaultAction("payment-service", "provider_latency", {"delay_ms": 1500, "jitter_ms": 300}),),
        incident_title="Checkout API p95 latency spike",
        incident_description="Checkout API p95 latency increased from approximately 200 ms to several seconds. "
                             "Investigate the issue and identify the probable root cause.",
        affected_service="order-service", severity="high",
        expected_observations=(
            ObservationCheck("payment-service p95 latency at least 2x baseline", "payment-service",
                             M.LATENCY_P95, "ratio_at_least", 2.0),
            ObservationCheck("order-service p95 latency at least 2x baseline", "order-service",
                             M.LATENCY_P95, "ratio_at_least", 2.0),
        ),
        test_procedure="baseline traffic -> start fault -> traffic -> verify p95 increase in payment and order "
                       "services -> investigate -> stop -> verify p95 recovers",
    ),
    Scenario(
        id="db-pool-exhaustion", name="Database connection pool exhaustion",
        description="Holds each payment transaction ~0.8 s (pg_sleep) on a 5-connection pool with higher "
                    "concurrency, causing pool waits and 2 s acquisition timeouts.",
        faults=(FaultAction("payment-service", "db_hold", {"hold_ms": 800}),),
        incident_title="Checkout slow and intermittently failing",
        incident_description="Checkout requests are slow and some fail with 5xx errors. Find the probable cause.",
        affected_service="order-service", severity="critical", traffic_rps=9, traffic_concurrency=20,
        expected_observations=(
            ObservationCheck("payment-service pool utilisation above 80%", "payment-service",
                             M.DB_POOL_UTILIZATION, "above", 0.8),
            ObservationCheck("payment-service pool wait p95 above 100 ms", "payment-service",
                             M.DB_POOL_WAIT_P95, "above", 0.1),
        ),
        test_procedure="fault + 9 rps -> verify pool utilisation and wait -> investigate -> stop -> verify",
    ),
    Scenario(
        id="memory-pressure", name="Memory pressure (simulated)",
        description="SIMULATED: Order Service allocates ~320 MB of page-touched memory (hard-capped) and runs a "
                    "churn thread; released automatically on stop/expiry.",
        faults=(FaultAction("order-service", "memory_pressure", {"target_mb": 320, "churn": True}),),
        incident_title="Order service memory alert and degraded responses",
        incident_description="Memory alerts fired for the order service and checkout responses look degraded.",
        affected_service="order-service", severity="medium",
        expected_observations=(
            ObservationCheck("order-service RSS at least 1.5x baseline", "order-service", M.MEMORY_RSS,
                             "ratio_at_least", 1.5),
        ),
        test_procedure="fault -> verify RSS growth -> investigate -> stop -> verify RSS returns",
        simulated_label="simulated memory pressure",
    ),
    Scenario(
        id="queue-backlog", name="Redis queue backlog",
        description="Pauses the payment-worker consumer while payments keep being produced to the "
                    "payments:settlement stream.",
        faults=(FaultAction("payment-worker", "paused"),),
        incident_title="Payments stuck in authorized state",
        incident_description="Customers report payments remain 'authorized' and are not settling.",
        affected_service="payment-service", severity="high",
        expected_observations=(
            ObservationCheck("settlement consumer lag above 50 messages", "payment-worker", M.QUEUE_BACKLOG,
                             "above", 50),
            ObservationCheck("oldest unprocessed message older than 30 s", "payment-worker", M.QUEUE_OLDEST_AGE,
                             "above", 30),
        ),
        test_procedure="pause worker -> traffic -> verify backlog -> investigate -> resume -> verify drain",
    ),
    Scenario(
        id="deployment-regression", name="Deployment-associated regression",
        description="Records a payment-service 2.5.0 deployment and switches the running release to 2.5.0, "
                    "whose per-rule fraud screening issues one DB query per rule (N+1).",
        faults=(FaultAction("payment-service", "release", {"version": "2.5.0"}),),
        incident_title="Checkout latency elevated",
        incident_description="Checkout latency is elevated; customers report slow order confirmation.",
        affected_service="order-service", severity="high", traffic_rps=4,
        deployment={"service": "payment-service", "version": "2.5.0",
                    "change_summary": "Fraud screening: evaluate velocity, amount and geo rules per payment "
                                      "against recent payment history"},
        expected_observations=(
            ObservationCheck("payment-service p95 latency at least 2x baseline", "payment-service",
                             M.LATENCY_P95, "ratio_at_least", 2.0),
        ),
        test_procedure="record deployment + switch release -> traffic -> verify latency -> investigate -> "
                       "rollback (stop) -> verify recovery",
    ),
)}


class ScenarioManager:
    def __init__(self, settings: Settings, db: Database, http: httpx.AsyncClient,
                 investigations: InvestigationService) -> None:
        self.settings = settings
        self.db = db
        self.http = http
        self.investigations = investigations
        self.tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self.timers: dict[uuid.UUID, asyncio.Task[None]] = {}
        # When a fault was last removed. Unknown before startup, so assume "just now":
        # a fault may have been active before the backend restarted.
        self.last_fault_cleared = datetime.now(UTC)

    def _mark_faults_cleared(self) -> None:
        self.last_fault_cleared = datetime.now(UTC)

    def settle_remaining_seconds(self) -> float:
        elapsed = (datetime.now(UTC) - self.last_fault_cleared).total_seconds()
        return max(0.0, METRIC_SETTLE_SECONDS - elapsed)

    async def _active_faults(self) -> dict[str, list[str]]:
        """Faults currently active on any synthetic service (unreachable services are skipped)."""
        active: dict[str, list[str]] = {}
        for service in self.settings.service_urls():
            try:
                snapshot = await self._admin("GET", service, "/faults")
            except APIError:
                continue
            names = list((snapshot.get("active") or {}).keys())
            if names:
                active[service] = names
        return active

    # ------------------------------------------------------------------ helpers
    def _require_enabled(self) -> None:
        if not self.settings.faults_allowed:
            raise APIError(403, "fault_injection_disabled",
                           "fault injection is disabled (requires ENVIRONMENT=development, "
                           "FAULT_INJECTION_ENABLED=true and FAULT_ADMIN_TOKEN)")

    def get(self, scenario_id: str) -> Scenario:
        if scenario_id not in SCENARIOS:
            raise APIError(404, "not_found", f"scenario '{scenario_id}' not found")
        return SCENARIOS[scenario_id]

    def _headers(self) -> dict[str, str]:
        return {"X-OpsLens-Admin-Token": self.settings.fault_admin_token.get_secret_value()}

    async def _admin(self, method: str, service: str, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{self.settings.service_urls()[service].rstrip('/')}/admin{path}"
        try:
            resp = await self.http.request(method, url, json=body, headers=self._headers(), timeout=10)
        except httpx.HTTPError as exc:
            raise APIError(502, "service_unreachable", f"{service} admin API unreachable: {type(exc).__name__}") \
                from None
        if resp.status_code == 404:
            raise APIError(502, "fault_api_unavailable",
                           f"{service} has no fault admin API (is FAULT_INJECTION_ENABLED set for the services?)")
        if resp.status_code >= 400:
            raise APIError(502, "fault_api_error", f"{service} admin API returned HTTP {resp.status_code}",
                           resp.text[:300])
        return resp.json()

    async def _active_run(self, scenario_id: str) -> m.ScenarioRun | None:
        async with self.db.sessions() as session:
            return (await session.execute(
                select(m.ScenarioRun).where(m.ScenarioRun.scenario_id == scenario_id,
                                            m.ScenarioRun.status == "running")
                .order_by(m.ScenarioRun.started_at.desc()).limit(1))).scalar_one_or_none()

    async def _record_deployment(self, service: str, version: str, summary: str) -> str:
        event = m.DeploymentEvent(service_name=service, version=version, deployment_timestamp=datetime.now(UTC),
                                  commit_sha=secrets.token_hex(6), change_summary=summary)
        async with self.db.sessions() as session, session.begin():
            session.add(event)
        return str(event.id)

    async def _update_run(self, run_id: uuid.UUID, **values: Any) -> None:
        async with self.db.sessions() as session, session.begin():
            await session.execute(update(m.ScenarioRun).where(m.ScenarioRun.id == run_id).values(**values))

    async def _merge_observations(self, run_id: uuid.UUID, **items: Any) -> None:
        async with self.db.sessions() as session, session.begin():
            run = await session.get(m.ScenarioRun, run_id)
            assert run is not None
            run.observations = {**(run.observations or {}), **items}

    # ------------------------------------------------------------------ operations
    async def start(self, scenario_id: str, duration_s: int | None = None, run_type: str = "manual"
                    ) -> m.ScenarioRun:
        self._require_enabled()
        scenario = self.get(scenario_id)
        if await self._active_run(scenario_id):
            raise APIError(409, "scenario_running", f"scenario '{scenario_id}' is already running")
        duration = min(max(duration_s or scenario.default_duration_s, 30), 900)
        observations: dict[str, Any] = {}
        if scenario.deployment:
            dep = scenario.deployment
            observations["deployment_event_ids"] = [
                await self._record_deployment(dep["service"], dep["version"], dep["change_summary"])]
        activated = []
        try:
            for f in scenario.faults:
                await self._admin("POST", f.service, f"/faults/{f.fault}",
                                  {"params": f.params, "duration_seconds": duration})
                activated.append(f)
        except APIError:
            for f in activated:  # never leave a partial fault active
                await self._admin("DELETE", f.service, f"/faults/{f.fault}")
            raise
        now = datetime.now(UTC)
        run = m.ScenarioRun(scenario_id=scenario_id, run_type=run_type, status="running", phase="fault_active",
                            started_at=now, expires_at=now + timedelta(seconds=duration),
                            observations={**observations, "fault_started_at": now.isoformat()})
        async with self.db.sessions() as session, session.begin():
            session.add(run)
        self.timers[run.id] = asyncio.create_task(self._expire(run.id, scenario_id, duration))
        return run

    async def _expire(self, run_id: uuid.UUID, scenario_id: str, duration: int) -> None:
        await asyncio.sleep(duration + 1)
        async with self.db.sessions() as session:
            run = await session.get(m.ScenarioRun, run_id)
        if run and run.status == "running":
            await self._deactivate(scenario_id)
            await self._update_run(run_id, status="expired", stopped_at=datetime.now(UTC), phase="expired")

    async def _deactivate(self, scenario_id: str) -> None:
        scenario = self.get(scenario_id)
        for f in scenario.faults:
            try:
                await self._admin("DELETE", f.service, f"/faults/{f.fault}")
            except APIError as exc:
                log.warning("fault deactivate failed: %s", exc.message)
        self._mark_faults_cleared()
        if scenario.deployment:
            await self._record_deployment(scenario.deployment["service"], "2.4.1",
                                          "Rollback to 2.4.1 (previous release)")

    async def stop(self, scenario_id: str) -> m.ScenarioRun:
        self._require_enabled()
        self.get(scenario_id)
        run = await self._active_run(scenario_id)
        if run is None:
            raise APIError(409, "scenario_not_running", f"scenario '{scenario_id}' is not running")
        await self._deactivate(scenario_id)
        timer = self.timers.pop(run.id, None)
        if timer:
            timer.cancel()
        await self._update_run(run.id, status="stopped", stopped_at=datetime.now(UTC),
                               phase="stopped" if run.run_type == "manual" else run.phase)
        run.status = "stopped"
        return run

    async def reset(self, scenario_id: str | None = None) -> dict[str, Any]:
        """Clear every fault on every service and close any running runs."""
        self._require_enabled()
        cleared: dict[str, Any] = {}
        for service in self.settings.service_urls():
            try:
                cleared[service] = (await self._admin("POST", service, "/faults/reset")).get("reset", [])
            except APIError as exc:
                cleared[service] = f"error: {exc.message}"
        self._mark_faults_cleared()
        async with self.db.sessions() as session, session.begin():
            query = select(m.ScenarioRun).where(m.ScenarioRun.status == "running")
            if scenario_id:
                query = query.where(m.ScenarioRun.scenario_id == scenario_id)
            runs = (await session.execute(query)).scalars().all()
            for run in runs:
                run.status, run.stopped_at, run.phase = "reset", datetime.now(UTC), "reset"
        for run in runs:
            for registry in (self.timers, self.tasks):
                task = registry.pop(run.id, None)
                if task:
                    task.cancel()
            scenario = SCENARIOS.get(run.scenario_id)
            if scenario and scenario.deployment:
                await self._record_deployment(scenario.deployment["service"], "2.4.1",
                                              "Rollback to 2.4.1 (previous release)")
        return {"cleared": cleared, "runs_reset": [str(r.id) for r in runs]}

    async def status(self, scenario_id: str) -> dict[str, Any]:
        scenario = self.get(scenario_id)
        async with self.db.sessions() as session:
            latest = (await session.execute(
                select(m.ScenarioRun).where(m.ScenarioRun.scenario_id == scenario_id)
                .order_by(m.ScenarioRun.started_at.desc()).limit(1))).scalar_one_or_none()
        live: dict[str, Any] = {}
        if self.settings.faults_allowed:
            for service in {f.service for f in scenario.faults}:
                try:
                    snapshot = await self._admin("GET", service, "/faults")
                    live[service] = snapshot.get("active", {})
                except APIError as exc:
                    live[service] = {"error": exc.message}
        return {"scenario": describe(scenario), "latest_run": run_dict(latest) if latest else None,
                "active_faults": live, "fault_injection_enabled": self.settings.faults_allowed}

    # ------------------------------------------------------------------ verification
    async def check_observations(self, scenario: Scenario, baseline_start: datetime, fault_start: datetime,
                                 end: datetime) -> list[dict[str, Any]]:
        prom = PrometheusClient(self.http, self.settings.prometheus_url)
        results = []
        for check in scenario.expected_observations:
            entry: dict[str, Any] = {"description": check.description, "passed": False}
            try:
                points = await prom.query_range(render(check.metric, check.service), baseline_start, end, 5)
                stats = analysis.series_stats(points, fault_start.timestamp())
                value = stats["incident_max"] if check.rule == "above" else stats["incident_mean"]
                if check.rule == "ratio_at_least":
                    ratio = stats["change_ratio"]
                    entry["passed"] = ratio is not None and ratio >= check.threshold
                    entry["observed"] = {"baseline_mean": stats["baseline_mean"], "fault_mean": value,
                                         "ratio": ratio}
                else:
                    entry["passed"] = value is not None and value > check.threshold
                    entry["observed"] = {"fault_max": value, "threshold": check.threshold}
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            results.append(entry)
        return results

    async def check_recovery(self, scenario: Scenario, fault_start: datetime, stop_at: datetime,
                             end: datetime) -> list[dict[str, Any]]:
        """Recovered when the metric over the final part of the recovery window is back near baseline."""
        prom = PrometheusClient(self.http, self.settings.prometheus_url)
        results = []
        eval_from = stop_at + timedelta(seconds=60)  # let 1m rate windows roll past the fault
        for check in scenario.expected_observations:
            entry: dict[str, Any] = {"description": f"recovered: {check.description}", "passed": False}
            try:
                base = await prom.query_range(render(check.metric, check.service),
                                              fault_start - timedelta(minutes=5), fault_start, 5)
                rec = await prom.query_range(render(check.metric, check.service), max(eval_from, stop_at), end, 5)
                b = analysis.series_stats(base, fault_start.timestamp() + 1)["baseline_mean"]
                r = analysis.series_stats(rec, 0)["incident_mean"]
                if check.rule == "ratio_at_least":
                    entry["passed"] = r is not None and b is not None and r < b * max(1.5, check.threshold * 0.75)
                else:
                    entry["passed"] = r is not None and r < check.threshold
                entry["observed"] = {"baseline_mean": b, "recovery_mean": r}
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            results.append(entry)
        return results

    # ------------------------------------------------------------------ full demo
    async def run_demo(self, scenario_id: str, baseline_s: int, fault_s: int, recovery_s: int,
                       mode: AgentMode | None) -> m.ScenarioRun:
        self._require_enabled()
        scenario = self.get(scenario_id)
        if await self._active_run(scenario_id):
            raise APIError(409, "scenario_running", f"scenario '{scenario_id}' is already running")
        active = await self._active_faults()
        if active:
            listing = ", ".join(f"{svc}: {', '.join(names)}" for svc, names in sorted(active.items()))
            raise APIError(409, "faults_active",
                           f"faults are still active ({listing}); stop or reset them before running a complete "
                           "demo, otherwise the baseline would be measured under a fault", {"active_faults": active})
        settle_s = round(self.settle_remaining_seconds(), 1)
        run = m.ScenarioRun(scenario_id=scenario_id, run_type="full_demo", status="running",
                            phase="settling_metrics" if settle_s > 0 else "baseline_traffic",
                            observations={"plan": {"baseline_s": baseline_s, "fault_s": fault_s,
                                                   "recovery_s": recovery_s, "settle_s": settle_s}})
        async with self.db.sessions() as session, session.begin():
            session.add(run)
        self.tasks[run.id] = asyncio.create_task(
            self._demo(run.id, scenario, baseline_s, fault_s, recovery_s, mode))
        return run

    async def _demo(self, run_id: uuid.UUID, scenario: Scenario, baseline_s: int, fault_s: int,
                    recovery_s: int, mode: AgentMode | None) -> None:
        order_url = self.settings.order_service_url
        fault_active = False
        try:
            # Wait until the 1m metric windows no longer contain an earlier fault's samples.
            # Re-read each time: a fault may be cleared elsewhere while we wait.
            while (remaining := self.settle_remaining_seconds()) > 0:  # noqa: ASYNC110 - deadline can move
                await asyncio.sleep(min(remaining, 5))
            await self._update_run(run_id, phase="baseline_traffic")
            baseline_start = datetime.now(UTC)
            t = await traffic.generate(self.http, order_url, baseline_s, scenario.traffic_rps,
                                       scenario.traffic_concurrency)
            await self._merge_observations(run_id, baseline_traffic=t.summary())
            await self._update_run(run_id, phase="fault_active")
            fault_run = await self._start_faults_for_demo(run_id, scenario, fault_s + 300)
            fault_active = True
            fault_start = datetime.fromisoformat(fault_run["fault_started_at"])
            t = await traffic.generate(self.http, order_url, fault_s, scenario.traffic_rps,
                                       scenario.traffic_concurrency)
            await self._merge_observations(run_id, fault_traffic=t.summary())
            await self._update_run(run_id, phase="verifying_telemetry")
            await asyncio.sleep(10)  # allow final scrapes
            fault_end = datetime.now(UTC)
            checks = await self.check_observations(scenario, baseline_start, fault_start, fault_end)
            await self._merge_observations(run_id, telemetry_checks=checks)
            await self._update_run(run_id, phase="investigating")
            async with self.db.sessions() as session, session.begin():
                incident = m.Incident(title=scenario.incident_title, description=scenario.incident_description,
                                      affected_service=scenario.affected_service, severity=scenario.severity,
                                      status="open", start_time=fault_start, end_time=fault_end)
                session.add(incident)
            await self._update_run(run_id, incident_id=incident.id)
            investigation = await self.investigations.start(incident.id, mode)
            await self._merge_observations(run_id, investigation_id=str(investigation.id))
            await self.investigations.wait(investigation.id, timeout=900)
            async with self.db.sessions() as session:
                inv = await session.get(m.Investigation, investigation.id)
                report = (await session.execute(select(m.Report).where(
                    m.Report.investigation_id == investigation.id))).scalar_one_or_none()
            await self._merge_observations(run_id, investigation={
                "status": inv.status if inv else None, "error": inv.error if inv else None,
                "root_cause_category": report.root_cause_category if report else None,
                "root_cause_service": report.root_cause_service if report else None,
                "verification": report.verification if report else None})
            await self._update_run(run_id, phase="stopping_fault")
            await self._deactivate(scenario.id)
            fault_active = False
            stop_at = datetime.now(UTC)
            await self._update_run(run_id, phase="recovery_traffic")
            t = await traffic.generate(self.http, order_url, recovery_s, scenario.traffic_rps,
                                       scenario.traffic_concurrency)
            await asyncio.sleep(10)
            recovery = await self.check_recovery(scenario, fault_start, stop_at, datetime.now(UTC))
            await self._merge_observations(run_id, recovery_traffic=t.summary(), recovery_checks=recovery)
            passed = all(c["passed"] for c in checks) and all(c["passed"] for c in recovery) and (
                inv is not None and inv.status == "completed")
            await self._update_run(run_id, status="completed" if passed else "failed", phase="done",
                                   stopped_at=datetime.now(UTC),
                                   error=None if passed else "one or more checks failed (see observations)")
        except asyncio.CancelledError:
            if fault_active:
                await self._deactivate(scenario.id)
            raise
        except Exception as exc:
            log.exception("demo run failed", extra={"scenario_id": scenario.id})
            if fault_active:
                await self._deactivate(scenario.id)
            await self._update_run(run_id, status="failed", phase="error", stopped_at=datetime.now(UTC),
                                   error=f"{type(exc).__name__}: {getattr(exc, 'message', str(exc))[:400]}")

    async def _start_faults_for_demo(self, run_id: uuid.UUID, scenario: Scenario, ttl: int) -> dict[str, Any]:
        if scenario.deployment:
            dep = scenario.deployment
            dep_id = await self._record_deployment(dep["service"], dep["version"], dep["change_summary"])
            await self._merge_observations(run_id, deployment_event_ids=[dep_id])
        started = datetime.now(UTC)
        for f in scenario.faults:
            await self._admin("POST", f.service, f"/faults/{f.fault}", {"params": f.params, "duration_seconds": ttl})
        await self._merge_observations(run_id, fault_started_at=started.isoformat())
        await self._update_run(run_id, expires_at=started + timedelta(seconds=ttl))
        return {"fault_started_at": started.isoformat()}

    async def shutdown(self) -> None:
        for registry in (self.tasks, self.timers):
            for task in registry.values():
                task.cancel()
        if self.settings.faults_allowed:
            for scenario in SCENARIOS.values():
                if await self._active_run(scenario.id):
                    await self._deactivate(scenario.id)


def describe(s: Scenario) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "description": s.description,
            "faults": [asdict(f) for f in s.faults],
            "incident_template": {"title": s.incident_title, "description": s.incident_description,
                                  "affected_service": s.affected_service, "severity": s.severity},
            "expected_observations": [{"description": o.description, "service": o.service,
                                       "metric": o.metric.value} for o in s.expected_observations],
            "test_procedure": s.test_procedure, "traffic": {"rps": s.traffic_rps,
                                                            "concurrency": s.traffic_concurrency},
            "default_duration_s": s.default_duration_s, "simulated_label": s.simulated_label,
            "records_deployment": s.deployment is not None}


def run_dict(run: m.ScenarioRun) -> dict[str, Any]:
    return {"id": str(run.id), "scenario_id": run.scenario_id, "run_type": run.run_type, "status": run.status,
            "phase": run.phase, "started_at": run.started_at.isoformat(),
            "expires_at": run.expires_at.isoformat() if run.expires_at else None,
            "stopped_at": run.stopped_at.isoformat() if run.stopped_at else None,
            "incident_id": str(run.incident_id) if run.incident_id else None,
            "observations": run.observations or {}, "error": run.error}
