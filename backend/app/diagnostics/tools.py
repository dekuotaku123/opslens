"""The seven allowlisted, read-only diagnostic tools."""

from __future__ import annotations

import asyncio
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text

from app.diagnostics import analysis, catalog
from app.diagnostics.clients import LokiClient, PrometheusClient, TempoClient
from app.diagnostics.metric_templates import TEMPLATES, MetricName, render
from app.diagnostics.registry import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.evidence.sanitize import clean_text, looks_like_instruction
from app.schemas.evidence import EvidenceDraft, Signal, SignalKind, SourceType

ServiceId = Literal["order-service", "user-service", "payment-service", "payment-worker"]
assert set(ServiceId.__args__) == set(catalog.SERVICES), "ServiceId literal must match the catalog"  # type: ignore[attr-defined]


def _now() -> datetime:
    return datetime.now(UTC)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WindowArgs(_Args):
    window_minutes: int | None = Field(default=None, ge=5, le=180,
                                       description="Override: look at the last N minutes before incident end")


# ============================================================== 1. dependencies
class DependencyArgs(_Args):
    service: ServiceId | None = None


async def inspect_service_dependencies(args: DependencyArgs, ctx: ToolContext) -> ToolResult:
    graph = catalog.graph_payload()
    focus = args.service or ctx.affected_service
    downstream = catalog.downstream_of(focus, include_datastores=True)
    upstream = catalog.upstream_of(focus)
    summary = (f"{focus} depends on {', '.join(downstream) or 'nothing'}; "
               f"called by {', '.join(upstream) or 'external clients'} (entrypoint: {graph['entrypoint']})")
    return ToolResult(summary=summary, evidence=[EvidenceDraft(
        source_type=SourceType.SYSTEM_CORRELATION, source_name="service_catalog", observed_at=_now(),
        service_name=focus, query_description=f"configured dependency graph around {focus}",
        summary=summary, relevant_fields={"downstream": downstream, "upstream": upstream, "graph": graph},
        source_reference="app/diagnostics/catalog.py",
    )])


# ============================================================== 2. Prometheus
class MetricsArgs(WindowArgs):
    service: ServiceId
    metrics: list[MetricName] = Field(min_length=1, max_length=4)

    @field_validator("metrics")
    @classmethod
    def unique(cls, value: list[MetricName]) -> list[MetricName]:
        if len(set(value)) != len(value):
            raise ValueError("metrics must be unique")
        return value

    @model_validator(mode="after")
    def supported_by_service(self) -> MetricsArgs:
        unsupported = [m.value for m in self.metrics if not catalog.supports_metric(self.service, m)]
        if unsupported:
            raise ValueError(f"{self.service} does not export: {', '.join(unsupported)}")
        return self


async def query_metrics(args: MetricsArgs, ctx: ToolContext) -> ToolResult:
    client = PrometheusClient(ctx.http, ctx.settings.prometheus_url)
    start, end = ctx.window(args.window_minutes)
    b_start, _ = ctx.baseline(start, end)
    step = max(5, int((end - b_start).total_seconds() / 120))

    async def one(metric: MetricName) -> EvidenceDraft:
        promql = render(metric, args.service)
        points = await client.query_range(promql, b_start, end, step)
        stats = analysis.series_stats(points, start.timestamp())
        signals = analysis.classify_metric(metric, args.service, stats)
        tmpl = TEMPLATES[metric]
        has_data = stats["incident_samples"] > 0
        summary = (f"{args.service} {analysis.describe(metric, stats)}" if has_data
                   else f"{args.service} {metric.value}: no samples in the incident window")
        return EvidenceDraft(
            source_type=SourceType.PROMETHEUS, source_name="prometheus", observed_at=end,
            window_start=start, window_end=end, service_name=args.service,
            query_description=f"{tmpl.description} for {args.service} (baseline vs incident window)",
            summary=summary,
            relevant_fields={"metric": metric.value, "unit": tmpl.unit, **stats,
                             "baseline_window": [b_start.isoformat(), start.isoformat()],
                             "values": analysis.downsample(points)},
            signals=signals, source_reference=promql,
        )

    evidence = list(await asyncio.gather(*(one(m) for m in args.metrics)))
    return ToolResult(summary="; ".join(e.summary for e in evidence), evidence=evidence)


# ============================================================== 3. Loki
class LogPattern(StrEnum):
    DATABASE_TIMEOUT = "database_timeout"
    HTTP_500 = "http_500"
    CONNECTION_REFUSED = "connection_refused"
    REQUEST_TIMEOUT = "request_timeout"
    RETRY_EXHAUSTION = "retry_exhaustion"
    REDIS_FAILURE = "redis_failure"
    QUEUE_FAILURE = "queue_failure"
    SLOW_OPERATION = "slow_operation"
    MEMORY_WARNING = "memory_warning"
    WORKER_STATE = "worker_state"


PATTERN_EVENTS: dict[LogPattern, tuple[str, ...]] = {
    LogPattern.DATABASE_TIMEOUT: ("db_pool_timeout",),
    LogPattern.HTTP_500: ("request_failed", "downstream_http_error"),
    LogPattern.CONNECTION_REFUSED: ("connection_refused",),
    LogPattern.REQUEST_TIMEOUT: ("downstream_timeout",),
    LogPattern.RETRY_EXHAUSTION: ("retry_exhausted",),
    LogPattern.REDIS_FAILURE: ("redis_error", "queue_publish_failed"),
    LogPattern.QUEUE_FAILURE: ("message_processing_failed", "message_dead_lettered", "settlement_backlog_growing"),
    LogPattern.SLOW_OPERATION: ("provider_authorization_slow",),
    LogPattern.MEMORY_WARNING: ("memory_high_watermark",),
    LogPattern.WORKER_STATE: ("worker_paused", "worker_resumed", "settlement_backlog_growing"),
}
EVENT_SIGNALS: dict[str, SignalKind] = {
    "db_pool_timeout": SignalKind.POOL_TIMEOUT_LOGS,
    "memory_high_watermark": SignalKind.MEMORY_WARNING_LOGS,
    "worker_paused": SignalKind.WORKER_STALL_LOGS,
    "settlement_backlog_growing": SignalKind.WORKER_STALL_LOGS,
    "provider_authorization_slow": SignalKind.SLOW_OPERATION_LOGS,
    "downstream_http_error": SignalKind.DOWNSTREAM_ERROR_LOGS,
    "downstream_timeout": SignalKind.DOWNSTREAM_ERROR_LOGS,
    "connection_refused": SignalKind.DOWNSTREAM_ERROR_LOGS,
    "retry_exhausted": SignalKind.DOWNSTREAM_ERROR_LOGS,
    "request_failed": SignalKind.ERROR_LOGS,
    "message_processing_failed": SignalKind.ERROR_LOGS,
    "message_dead_lettered": SignalKind.ERROR_LOGS,
    "redis_error": SignalKind.ERROR_LOGS,
    "queue_publish_failed": SignalKind.ERROR_LOGS,
}
STRONG_AT = {"worker_paused": 1, "memory_high_watermark": 2}
ALL_EVENTS = sorted({e for evs in PATTERN_EVENTS.values() for e in evs})
LEVELS = {"ERROR": "ERROR", "WARN": "ERROR|WARN", "INFO": "ERROR|WARN|INFO"}


class LogArgs(WindowArgs):
    service: ServiceId
    patterns: list[LogPattern] = Field(default_factory=list, max_length=6,
                                       description="Empty = all known problem patterns")
    level: Literal["ERROR", "WARN", "INFO"] | None = None
    limit: int = Field(default=10, ge=1, le=30, description="Max sample lines returned")


def _versions(entries: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    seen: dict[str, list[int]] = defaultdict(list)
    for e in entries:
        version = e["labels"].get("version")
        if version:
            seen[clean_text(version, 20)].append(e["ts_ns"])
    return {v: {"first_seen": _iso(min(ts)), "last_seen": _iso(max(ts))} for v, ts in seen.items()}


def _iso(ts_ns: int) -> str:
    return datetime.fromtimestamp(ts_ns / 1e9, tz=UTC).isoformat()


async def search_logs(args: LogArgs, ctx: ToolContext) -> ToolResult:
    client = LokiClient(ctx.http, ctx.settings.loki_url)
    start, end = ctx.window(args.window_minutes)
    b_start, _ = ctx.baseline(start, end)
    events = sorted({e for p in (args.patterns or list(LogPattern)) for e in PATTERN_EVENTS[p]})
    selector = f'{{service_name="{args.service}"}}'
    logql = f'{selector} | event=~"{"|".join(events)}"'
    if args.level:
        logql += f' | {ctx.settings.loki_severity_label}=~"{LEVELS[args.level]}"'
    entries, version_entries = await asyncio.gather(
        client.query_range(logql, start, end, 200),
        client.query_range(selector, b_start, end, 200),
    )
    counts: Counter[str] = Counter()
    downstream_targets: Counter[str] = Counter()
    samples: list[dict[str, Any]] = []
    flagged = 0
    for e in entries:
        event = e["labels"].get("event", "")
        if event not in ALL_EVENTS:  # only allowlisted event names are trusted as keys
            continue
        counts[event] += 1
        if e["labels"].get("downstream") in catalog.SERVICES:
            downstream_targets[e["labels"]["downstream"]] += 1
        if len(samples) < args.limit:
            message = clean_text(e["line"])
            if looks_like_instruction(message):
                flagged += 1
            samples.append({
                "timestamp": _iso(e["ts_ns"]), "event": event,
                "level": e["labels"].get(ctx.settings.loki_severity_label) or e["labels"].get("detected_level"),
                "message": message, "trace_id": clean_text(e["labels"].get("trace_id", ""), 40) or None,
                "version": clean_text(e["labels"].get("version", ""), 20) or None,
            })
    signals: list[Signal] = []
    by_kind: dict[tuple[SignalKind, str], int] = defaultdict(int)
    strong_kinds: set[tuple[SignalKind, str]] = set()
    for event, count in counts.items():
        kind = EVENT_SIGNALS[event]
        target: str = args.service
        if kind == SignalKind.DOWNSTREAM_ERROR_LOGS and downstream_targets:
            target = downstream_targets.most_common(1)[0][0]
        by_kind[(kind, target)] += count
        if count >= STRONG_AT.get(event, 3):
            strong_kinds.add((kind, target))
    for (kind, target), count in by_kind.items():
        signals.append(Signal(kind=kind, service=target, strength="strong" if (kind, target) in strong_kinds
                              else "weak", detail=f"{count} matching log events in {args.service}"))
    versions = _versions(version_entries)
    if len(versions) > 1:
        newest = max(versions.items(), key=lambda kv: kv[1]["first_seen"])
        first_seen = datetime.fromisoformat(newest[1]["first_seen"])
        if start - timedelta(minutes=30) <= first_seen <= end:
            signals.append(Signal(kind=SignalKind.VERSION_CHANGE_OBSERVED, service=args.service, strength="weak",
                                  detail=f"version {newest[0]} first logged at {newest[1]['first_seen']}"))
    total = sum(counts.values())
    summary = (f"{args.service}: {total} matching log events"
               + (f" ({', '.join(f'{k}={v}' for k, v in counts.most_common(6))})" if total else "")
               + (f"; versions seen: {', '.join(sorted(versions))}" if versions else ""))
    return ToolResult(summary=summary, evidence=[EvidenceDraft(
        source_type=SourceType.LOKI, source_name="loki", observed_at=end, window_start=start, window_end=end,
        service_name=args.service,
        query_description=f"log events {', '.join(events)} for {args.service}"
                          + (f" at level >= {args.level}" if args.level else ""),
        summary=summary,
        relevant_fields={"event_counts": dict(counts), "count_capped_at": 200, "samples": samples,
                         "versions_observed": versions, "instruction_like_lines_flagged": flagged},
        signals=signals, source_reference=logql,
    )])


# ============================================================== 4. Tempo
class TraceArgs(WindowArgs):
    service: ServiceId
    mode: Literal["slow", "errors"] = "slow"
    min_duration_ms: int = Field(default=500, ge=50, le=30_000)
    limit: int = Field(default=4, ge=1, le=5)


async def search_traces(args: TraceArgs, ctx: ToolContext) -> ToolResult:
    client = TempoClient(ctx.http, ctx.settings.tempo_url)
    start, end = ctx.window(args.window_minutes)
    if args.mode == "slow":
        traceql = (f'{{ resource.service.name = "{args.service}" && kind = server '
                   f"&& duration > {args.min_duration_ms}ms }}")
    else:
        traceql = f'{{ resource.service.name = "{args.service}" && status = error }}'
    found = await client.search(traceql, start, end, 20)
    found.sort(key=lambda t: t.get("durationMs") or 0, reverse=True)
    selected = found[: args.limit]
    payloads = await asyncio.gather(*(client.get_trace(t["traceID"]) for t in selected))
    analyses = [analysis.analyze_trace(analysis.parse_otlp_trace(p)) for p in payloads]
    analyses = [a for a in analyses if a]
    signals = analysis.trace_signals(analyses, args.mode)
    if not found:
        summary = f"no {args.mode} traces for {args.service} in window ({traceql})"
    else:
        tops = ", ".join(f"{a['trace_id'][:12]} {a['duration_ms']:.0f}ms" for a in analyses[:3])
        summary = f"{len(found)} {args.mode} traces for {args.service}; analysed {len(analyses)} ({tops})"
        if signals:
            summary += "; " + "; ".join(s.detail for s in signals[:2])
    return ToolResult(summary=summary, evidence=[EvidenceDraft(
        source_type=SourceType.TEMPO, source_name="tempo", observed_at=end, window_start=start, window_end=end,
        service_name=args.service,
        query_description=f"{args.mode} traces for {args.service}"
                          + (f" (> {args.min_duration_ms} ms)" if args.mode == "slow" else ""),
        summary=summary,
        relevant_fields={"matched_traces": len(found), "trace_ids": [a["trace_id"] for a in analyses],
                         "analyses": analyses},
        signals=signals, source_reference=traceql,
    )])


# ============================================================== 5. Deployments
class DeploymentArgs(_Args):
    service: ServiceId | None = None
    lookback_minutes: int = Field(default=120, ge=10, le=1440)


CORRELATION_BEFORE = timedelta(minutes=30)
CORRELATION_AFTER = timedelta(minutes=5)


async def get_deployment_history(args: DeploymentArgs, ctx: ToolContext) -> ToolResult:
    if ctx.readonly_sessions is None:
        raise RuntimeError("read-only diagnostics database is not configured")
    since = ctx.incident_start - timedelta(minutes=args.lookback_minutes)
    sql = ("SELECT id, service_name, version, deployment_timestamp, commit_sha, change_summary "
           "FROM deployment_events WHERE deployment_timestamp BETWEEN :since AND :until "
           + ("AND service_name = :svc " if args.service else "")
           + "ORDER BY deployment_timestamp DESC LIMIT 20")
    params: dict[str, Any] = {"since": since, "until": ctx.incident_end}
    if args.service:
        params["svc"] = args.service
    async with ctx.readonly_sessions() as session:
        rows = (await session.execute(text(sql), params)).mappings().all()
    evidence: list[EvidenceDraft] = []
    correlated_services: set[str] = set()
    for row in rows[:5]:
        ts: datetime = row["deployment_timestamp"]
        minutes_before = round((ctx.incident_start - ts).total_seconds() / 60, 1)
        relation = (f"{minutes_before} min before" if minutes_before >= 0
                    else f"{abs(minutes_before)} min after")
        in_window = ctx.incident_start - CORRELATION_BEFORE <= ts <= ctx.incident_start + CORRELATION_AFTER
        signals = []
        if row["service_name"] in catalog.SERVICES:
            if in_window:
                correlated_services.add(row["service_name"])
            signals.append(Signal(
                kind=SignalKind.DEPLOYMENT_PRECEDED_INCIDENT, service=row["service_name"],
                strength="strong" if in_window else "weak",
                detail=f"{row['service_name']} {row['version']} deployed {relation} incident start"
                       " (temporal correlation only)",
            ))
        summary = (f"{row['service_name']} deployed {clean_text(row['version'], 32)} "
                   f"(commit {row['commit_sha'][:10]}) {relation} incident start")
        evidence.append(EvidenceDraft(
            source_type=SourceType.DEPLOYMENT, source_name="postgres.deployment_events", observed_at=ts,
            window_start=since, window_end=ctx.incident_end, service_name=row["service_name"],
            query_description="deployment history (read-only role)", summary=summary,
            relevant_fields={"version": clean_text(row["version"], 32), "commit_sha": row["commit_sha"],
                             "deployment_timestamp": ts.isoformat(), "minutes_before_incident": minutes_before,
                             "within_correlation_window": in_window,
                             "change_summary": clean_text(row["change_summary"], 300)},
            signals=signals, source_reference=f"deployment_events.id={row['id']}",
        ))
    checked = [args.service] if args.service else list(catalog.SERVICES)
    quiet = [s for s in checked if s not in correlated_services]
    if quiet:
        evidence.append(EvidenceDraft(
            source_type=SourceType.DEPLOYMENT, source_name="postgres.deployment_events", observed_at=_now(),
            window_start=ctx.incident_start - CORRELATION_BEFORE, window_end=ctx.incident_end,
            service_name=args.service,
            query_description="absence of deployments in the correlation window",
            summary=f"no deployments within 30 min before incident start for: {', '.join(quiet)}",
            relevant_fields={"services": quiet, "lookback_minutes": args.lookback_minutes,
                             "total_deployments_in_lookback": len(rows)},
            signals=[Signal(kind=SignalKind.NO_RECENT_DEPLOYMENT, service=s, strength="strong",
                            detail=f"no {s} deployment in [start-30m, start+5m]") for s in quiet],
            source_reference="deployment_events (no matching rows)",
        ))
    summary = f"{len(rows)} deployments in lookback; correlated with incident start: " + (
        ", ".join(sorted(correlated_services)) or "none")
    return ToolResult(summary=summary, evidence=evidence)


# ============================================================== 6. Health
class HealthArgs(_Args):
    services: list[ServiceId] = Field(default_factory=list, max_length=4, description="Empty = all services")


async def check_service_health(args: HealthArgs, ctx: ToolContext) -> ToolResult:
    urls = ctx.settings.service_urls()
    targets: list[str] = list(dict.fromkeys(args.services)) or list(catalog.SERVICES)

    async def one(service: str) -> EvidenceDraft:
        started = time.perf_counter()
        body: dict[str, Any] = {}
        try:
            resp = await ctx.http.get(f"{urls[service]}/health", timeout=3.0)
            body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            status = str(body.get("status", "down" if resp.status_code >= 500 else "unknown"))
            error = None
        except Exception as exc:
            status, error = "unreachable", type(exc).__name__
        latency = round((time.perf_counter() - started) * 1000, 1)
        checks = {k: v.get("status") for k, v in (body.get("checks") or {}).items() if isinstance(v, dict)}
        consumer = body.get("consumer") if isinstance(body.get("consumer"), dict) else None
        signals = []
        if status in ("down", "unreachable"):
            signals.append(Signal(kind=SignalKind.SERVICE_UNHEALTHY, service=service, strength="strong",
                                  detail=f"health={status}"))
        elif status == "degraded":
            signals.append(Signal(kind=SignalKind.SERVICE_UNHEALTHY, service=service, strength="weak",
                                  detail=f"health=degraded; checks={checks}"))
        else:
            signals.append(Signal(kind=SignalKind.SERVICE_HEALTHY, service=service, strength="weak",
                                  detail="health=ok"))
        if consumer and consumer.get("state") == "paused":
            signals.append(Signal(kind=SignalKind.WORKER_PAUSED, service=service, strength="strong",
                                  detail="consumer reports state=paused"))
        summary = f"{service} health={status} ({latency} ms)" + (
            f", consumer={consumer.get('state')}" if consumer else "") + (
            f", failing checks: {[k for k, v in checks.items() if v != 'ok']}" if any(
                v != "ok" for v in checks.values()) else "")
        return EvidenceDraft(
            source_type=SourceType.SERVICE_HEALTH, source_name="service /health", observed_at=_now(),
            service_name=service, query_description=f"GET {service} /health", summary=summary,
            relevant_fields={"status": status, "response_ms": latency, "checks": checks,
                             "version": clean_text(body.get("version", ""), 20) or None,
                             "consumer": consumer, "error": error},
            signals=signals, source_reference=f"{urls[service]}/health",
        )

    evidence = list(await asyncio.gather(*(one(s) for s in targets)))
    return ToolResult(summary="; ".join(e.summary for e in evidence), evidence=evidence)


# ============================================================== 7. Correlation
class CorrelationArgs(_Args):
    focus_service: ServiceId | None = None


def correlate(evidence: list[Any], affected: str) -> tuple[list[str], list[Signal], list[str]]:
    """Cross-source correlation over already-collected evidence (pure function)."""
    signals_by: dict[tuple[SignalKind, str], set[str]] = defaultdict(set)
    for ev in evidence:
        for sig in ev.signals:
            signals_by[(sig.kind, sig.service)].add(str(ev.source_type))

    def has(kind: SignalKind, svc: str) -> bool:
        return (kind, svc) in signals_by

    findings: list[str] = []
    derived: list[Signal] = []
    suggestions: list[str] = []
    affected_slow = has(SignalKind.LATENCY_ELEVATED, affected)
    for down in catalog.downstream_of(affected):
        down_slow = has(SignalKind.LATENCY_ELEVATED, down)
        dominant = has(SignalKind.SLOW_SPAN_DOMINANT, down)
        if affected_slow and (down_slow or dominant):
            strong = down_slow and dominant
            findings.append(f"{affected} latency is elevated and {down} (a downstream dependency) "
                            f"{'shows elevated latency and dominates trace time' if strong else 'is implicated'}")
            derived.append(Signal(kind=SignalKind.DOWNSTREAM_ATTRIBUTION, service=down,
                                  strength="strong" if strong else "weak",
                                  detail=f"latency of {affected} attributed to downstream {down}"))
    for svc in catalog.SERVICES:
        if has(SignalKind.DEPLOYMENT_PRECEDED_INCIDENT, svc) and (
                has(SignalKind.LATENCY_ELEVATED, svc) or has(SignalKind.DB_QUERY_FANOUT, svc)):
            findings.append(f"a {svc} deployment preceded the incident and {svc} shows a regression "
                            "(correlation, not proof of causation)")
        if has(SignalKind.POOL_SATURATED, svc) and has(SignalKind.LATENCY_ELEVATED, svc):
            findings.append(f"{svc} DB pool saturation coincides with elevated latency")
        if has(SignalKind.LATENCY_ELEVATED, svc) and not any(
                has(k, svc) for k in (SignalKind.POOL_SATURATED, SignalKind.POOL_NORMAL)):
            suggestions.append(f"query_metrics {svc} db_pool_utilization")
        if has(SignalKind.SLOW_SPAN_DOMINANT, svc) and not any(
                (SignalKind.LATENCY_ELEVATED, svc) == k or (SignalKind.LATENCY_NORMAL, svc) == k
                for k in signals_by):
            suggestions.append(f"query_metrics {svc} latency_p95")
    if has(SignalKind.WORKER_PAUSED, "payment-worker") and not has(SignalKind.QUEUE_BACKLOG_GROWING,
                                                                   "payment-worker"):
        suggestions.append("query_metrics payment-worker queue_backlog")
    return findings, derived, suggestions


async def correlate_evidence(args: CorrelationArgs, ctx: ToolContext) -> ToolResult:
    affected = args.focus_service or ctx.affected_service
    findings, derived, suggestions = correlate(ctx.evidence, affected)
    summary = "; ".join(findings) if findings else "no cross-source correlations found in collected evidence"
    return ToolResult(summary=summary, evidence=[EvidenceDraft(
        source_type=SourceType.SYSTEM_CORRELATION, source_name="opslens.correlation", observed_at=_now(),
        window_start=ctx.incident_start, window_end=ctx.incident_end, service_name=affected,
        query_description=f"deterministic correlation over {len(ctx.evidence)} evidence items",
        summary=summary[:600],
        relevant_fields={"findings": findings, "suggested_checks": suggestions,
                         "inputs": [e.evidence_id for e in ctx.evidence][:40]},
        signals=derived, source_reference="app/diagnostics/tools.py:correlate",
    )])


# ============================================================== registry
def build_registry(tool_timeout: float = 20.0) -> ToolRegistry:
    reg = ToolRegistry()
    specs: list[tuple[str, str, type[BaseModel], Any, int, set[str]]] = [
        ("inspect_service_dependencies", "Configured service dependency graph around a service", DependencyArgs,
         inspect_service_dependencies, 32_000, {"read:catalog"}),
        ("query_metrics", "Prometheus metrics (baseline vs incident) from approved query templates",
         MetricsArgs, query_metrics, 24_000, {"read:prometheus"}),
        ("search_logs", "Loki log events matching approved problem patterns", LogArgs, search_logs, 16_000,
         {"read:loki"}),
        ("search_traces", "Tempo slow or error traces with per-service time breakdown", TraceArgs,
         search_traces, 24_000, {"read:tempo"}),
        ("get_deployment_history", "Deployments near the incident window (read-only DB role)", DeploymentArgs,
         get_deployment_history, 12_000, {"read:deployments"}),
        ("check_service_health", "Current /health of services incl. dependency and consumer state",
         HealthArgs, check_service_health, 12_000, {"read:health"}),
        ("correlate_evidence", "Deterministic cross-source correlation of evidence collected so far",
         CorrelationArgs, correlate_evidence, 8_000, {"read:evidence"}),
    ]
    for name, desc, model, fn, max_bytes, perms in specs:
        reg.register(ToolSpec(name=name, description=desc, input_model=model, executor=fn,
                              timeout_seconds=tool_timeout, max_response_bytes=max_bytes,
                              permissions=frozenset(perms)))
    return reg
