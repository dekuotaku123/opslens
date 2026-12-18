"""Deterministic hypothesis generation, verification and ranking.

The LLM may *propose* hypotheses and cite evidence, but verification categories
are computed here from machine-checkable signals: evidence existence, relevance
(same service), time-window alignment, independent primary sources and
contradicting evidence. Wording from the model can never upgrade a verdict.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.diagnostics import catalog
from app.diagnostics.metric_templates import MetricName
from app.schemas.agent import (
    VERIFICATION_RANK,
    HypothesisCategory,
    HypothesisState,
    PlannedToolCall,
    Verification,
)
from app.schemas.evidence import PRIMARY_SOURCES, EvidenceRecord, SignalKind, SourceType

C = HypothesisCategory
K = SignalKind


@dataclass(frozen=True)
class CategoryRule:
    support: frozenset[SignalKind]
    contradict: frozenset[SignalKind]
    mandatory: frozenset[SignalKind] = frozenset()
    specificity: int = 1
    title: str = ""
    checks: tuple[tuple[str, dict[str, Any]], ...] = field(default_factory=tuple)


RULES: dict[HypothesisCategory, CategoryRule] = {
    C.SERVICE_LATENCY_REGRESSION: CategoryRule(
        support=frozenset({K.LATENCY_ELEVATED, K.SLOW_SPAN_DOMINANT, K.SLOW_OPERATION_LOGS}),
        contradict=frozenset({K.LATENCY_NORMAL}),
        specificity=1, title="latency regression in {service}",
        checks=(("query_metrics", {"metrics": ["latency_p95", "error_rate"]}),
                ("search_traces", {"mode": "slow"}),
                ("search_logs", {"patterns": ["slow_operation", "request_timeout"]})),
    ),
    C.DB_POOL_CONTENTION: CategoryRule(
        support=frozenset({K.POOL_SATURATED, K.POOL_WAIT_ELEVATED, K.POOL_TIMEOUT_LOGS, K.POOL_ACQUIRE_SLOW}),
        contradict=frozenset({K.POOL_NORMAL}),
        specificity=2, title="database connection pool contention in {service}",
        checks=(("query_metrics", {"metrics": ["db_pool_utilization", "db_pool_wait_p95"]}),
                ("search_logs", {"patterns": ["database_timeout"]})),
    ),
    C.MEMORY_PRESSURE: CategoryRule(
        support=frozenset({K.MEMORY_ELEVATED, K.MEMORY_WARNING_LOGS}),
        contradict=frozenset({K.MEMORY_NORMAL}),
        specificity=2, title="memory pressure in {service}",
        checks=(("query_metrics", {"metrics": ["memory_rss"]}),
                ("search_logs", {"patterns": ["memory_warning"]})),
    ),
    C.QUEUE_BACKLOG: CategoryRule(
        support=frozenset({K.QUEUE_BACKLOG_GROWING, K.WORKER_PAUSED, K.WORKER_STALL_LOGS,
                           K.WORKER_PROCESSING_SLOW}),
        contradict=frozenset({K.QUEUE_NORMAL}),
        specificity=2, title="settlement queue backlog ({service} not keeping up)",
        checks=(("query_metrics", {"metrics": ["queue_backlog", "queue_oldest_age", "worker_processing_p95"]}),
                ("check_service_health", {}),
                ("search_logs", {"patterns": ["worker_state", "queue_failure"]})),
    ),
    C.DEPLOYMENT_REGRESSION: CategoryRule(
        support=frozenset({K.DEPLOYMENT_PRECEDED_INCIDENT, K.LATENCY_ELEVATED, K.ERROR_RATE_ELEVATED,
                           K.DB_QUERY_FANOUT, K.VERSION_CHANGE_OBSERVED, K.SLOW_SPAN_DOMINANT}),
        contradict=frozenset({K.NO_RECENT_DEPLOYMENT}),
        mandatory=frozenset({K.DEPLOYMENT_PRECEDED_INCIDENT}),
        specificity=2, title="regression associated with a recent {service} deployment",
        checks=(("get_deployment_history", {}),
                ("search_traces", {"mode": "slow"}),
                ("query_metrics", {"metrics": ["latency_p95", "error_rate"]})),
    ),
    C.DEPENDENCY_FAILURE: CategoryRule(
        support=frozenset({K.SERVICE_UNHEALTHY, K.ERROR_RATE_ELEVATED, K.DOWNSTREAM_ERROR_LOGS, K.ERROR_TRACES,
                           K.ERROR_LOGS}),
        contradict=frozenset({K.ERROR_RATE_NORMAL}),
        specificity=1, title="{service} failing / returning errors",
        checks=(("query_metrics", {"metrics": ["error_rate"]}),
                ("search_logs", {"patterns": ["http_500", "connection_refused", "retry_exhaustion"]}),
                ("search_traces", {"mode": "errors"})),
    ),
}

TRIGGERS: dict[SignalKind, HypothesisCategory] = {
    K.LATENCY_ELEVATED: C.SERVICE_LATENCY_REGRESSION,
    K.SLOW_SPAN_DOMINANT: C.SERVICE_LATENCY_REGRESSION,
    K.POOL_SATURATED: C.DB_POOL_CONTENTION,
    K.POOL_WAIT_ELEVATED: C.DB_POOL_CONTENTION,
    K.POOL_TIMEOUT_LOGS: C.DB_POOL_CONTENTION,
    K.POOL_ACQUIRE_SLOW: C.DB_POOL_CONTENTION,
    K.MEMORY_ELEVATED: C.MEMORY_PRESSURE,
    K.MEMORY_WARNING_LOGS: C.MEMORY_PRESSURE,
    K.QUEUE_BACKLOG_GROWING: C.QUEUE_BACKLOG,
    K.WORKER_PAUSED: C.QUEUE_BACKLOG,
    K.WORKER_STALL_LOGS: C.QUEUE_BACKLOG,
    K.DEPLOYMENT_PRECEDED_INCIDENT: C.DEPLOYMENT_REGRESSION,
    K.SERVICE_UNHEALTHY: C.DEPENDENCY_FAILURE,
    K.ERROR_RATE_ELEVATED: C.DEPENDENCY_FAILURE,
    K.DOWNSTREAM_ERROR_LOGS: C.DEPENDENCY_FAILURE,
    K.ERROR_TRACES: C.DEPENDENCY_FAILURE,
}

HEALTH_VALIDITY = timedelta(minutes=60)


def _aligned(ev: EvidenceRecord, start: datetime, end: datetime) -> bool:
    """Evidence must describe the incident window (health is a point-in-time probe)."""
    if ev.source_type == SourceType.SERVICE_HEALTH:
        return start <= ev.observed_at <= end + HEALTH_VALIDITY
    if ev.source_type == SourceType.DEPLOYMENT:
        return True  # deployment signals encode their own correlation window
    if ev.window_start is None or ev.window_end is None:
        return False
    return ev.window_start < end and ev.window_end > start


def generate_rule_hypotheses(evidence: list[EvidenceRecord], affected: str) -> list[HypothesisState]:
    seen: dict[tuple[str, str], HypothesisState] = {}
    for ev in evidence:
        if ev.source_type not in PRIMARY_SOURCES:
            continue
        for sig in ev.signals:
            category = TRIGGERS.get(sig.kind)
            if category is None or sig.service not in catalog.SERVICES:
                continue
            if sig.kind == K.DEPLOYMENT_PRECEDED_INCIDENT and sig.strength != "strong":
                continue
            key = (category.value, sig.service)
            if key not in seen:
                seen[key] = HypothesisState(
                    category=category, service=sig.service, origin="rule",
                    description=RULES[category].title.format(service=sig.service).capitalize(),
                )
    return list(seen.values())


_ALL_SERVICES = tuple(catalog.SERVICES)
_ALL_PATTERNS = ("database_timeout", "http_500", "connection_refused", "request_timeout", "retry_exhaustion",
                 "redis_failure", "queue_failure", "slow_operation", "memory_warning", "worker_state")


def call_atoms(tool: str, args: dict[str, Any]) -> set[tuple[str, ...]]:
    """Decompose a call into atomic facts so coverage can be checked by set inclusion."""
    raw = args.get("service")
    svc = str(raw) if raw else ""
    if tool == "query_metrics":
        return {(tool, svc, str(m)) for m in args.get("metrics", [])}
    if tool == "search_logs":
        return {(tool, svc, str(p)) for p in (args.get("patterns") or _ALL_PATTERNS)}
    if tool == "search_traces":
        return {(tool, svc, str(args.get("mode", "slow")))}
    if tool == "get_deployment_history":
        return {(tool, s) for s in ([svc] if svc else _ALL_SERVICES)}
    if tool == "check_service_health":
        return {(tool, str(s)) for s in (args.get("services") or _ALL_SERVICES)}
    if tool == "inspect_service_dependencies":
        return {(tool, svc or "*")}
    return {(tool,)}


def executed_atoms(executed: list[Any]) -> set[tuple[str, ...]]:
    atoms: set[tuple[str, ...]] = set()
    for e in executed:
        if e.status == "completed":
            atoms |= call_atoms(e.tool_name, e.arguments)
    return atoms


def _signature(call: PlannedToolCall) -> str:
    return call.tool_name + repr(sorted(call_atoms(call.tool_name, call.arguments)))


def suggested_checks(h: HypothesisState, executed: set[tuple[str, ...]]) -> list[PlannedToolCall]:
    out: list[PlannedToolCall] = []
    for tool, template in RULES[h.category].checks:
        args = dict(template)
        if tool in ("query_metrics", "search_logs", "search_traces"):
            args["service"] = h.service
        if tool == "get_deployment_history":
            args["service"] = h.service
        if tool == "check_service_health":
            args["services"] = [h.service]
        if tool == "query_metrics":
            args["metrics"] = [m for m in args["metrics"] if catalog.supports_metric(h.service, MetricName(m))
                               and (tool, h.service, m) not in executed]
            if not args["metrics"]:
                continue
        if tool == "search_logs":
            args["patterns"] = [p for p in args["patterns"] if (tool, h.service, p) not in executed]
            if not args["patterns"]:
                continue
        if call_atoms(tool, args) <= executed:
            continue
        out.append(PlannedToolCall(tool_name=tool, arguments=args,
                                   reason=f"collect missing evidence for: {h.description[:120]}",
                                   expected_value="confirms or contradicts this hypothesis",
                                   related_hypothesis=f"{h.category.value}:{h.service}"))
    return out


def verify(h: HypothesisState, evidence: list[EvidenceRecord], start: datetime, end: datetime,
           executed: set[tuple[str, ...]], final: bool) -> HypothesisState:
    rule = RULES[h.category]
    support: list[tuple[EvidenceRecord, Any]] = []
    contra: list[tuple[EvidenceRecord, Any]] = []
    for ev in evidence:
        if ev.source_type not in PRIMARY_SOURCES or not _aligned(ev, start, end):
            continue
        for sig in ev.signals:
            if sig.service != h.service:
                continue
            if sig.kind in rule.support:
                support.append((ev, sig))
            elif sig.kind in rule.contradict:
                contra.append((ev, sig))
    strong_sources = {str(ev.source_type) for ev, s in support if s.strength == "strong"}
    any_sources = {str(ev.source_type) for ev, _ in support}
    strong_contra = [c for c in contra if c[1].strength == "strong"]
    mandatory_strong = any(s.kind in rule.mandatory and s.strength == "strong" for _, s in support)
    mandatory_any = any(s.kind in rule.mandatory for _, s in support)

    if rule.mandatory and not mandatory_strong:
        level = Verification.LOW if (mandatory_any and any_sources) else Verification.UNVERIFIED
    elif not any_sources:
        level = Verification.UNVERIFIED
    elif len(strong_sources) >= 2:
        level = Verification.HIGH
    elif strong_sources or len(any_sources) >= 2:
        level = Verification.MEDIUM
    else:
        level = Verification.LOW
    if strong_contra and level != Verification.UNVERIFIED:
        level = Verification.LOW
    elif contra and level == Verification.HIGH:
        level = Verification.MEDIUM

    rejected = bool(strong_contra) and not strong_sources
    if rule.mandatory and any(c[1].kind == K.NO_RECENT_DEPLOYMENT for c in contra) and not mandatory_strong:
        rejected = True
    if rejected:
        status = "rejected"
    elif level in (Verification.HIGH, Verification.MEDIUM):
        status = "verified"
    else:
        status = "unverified" if final else "candidate"

    observed = {s.kind for _, s in support}
    missing = [k.value for k in sorted(rule.support - observed, key=lambda k: k.value)]
    suggestions = suggested_checks(h, executed)
    explanation_parts = [
        f"{len(support)} supporting signal(s) from {len(any_sources)} independent source(s)"
        f" ({', '.join(sorted(any_sources)) or 'none'}); strong: {', '.join(sorted(strong_sources)) or 'none'}",
    ]
    if contra:
        explanation_parts.append(
            "contradicted by " + "; ".join(f"{s.kind.value} ({ev.evidence_id})" for ev, s in contra[:3]))
    if rule.mandatory and not mandatory_strong:
        explanation_parts.append("required deployment correlation not established")
    if h.category == C.DEPLOYMENT_REGRESSION and mandatory_strong:
        explanation_parts.append("deployment timing is a correlation; causation is not proven")
    return h.model_copy(update={
        "verification": level,
        "status": status,
        "supporting_evidence_ids": sorted({ev.evidence_id for ev, _ in support}),
        "contradicting_evidence_ids": sorted({ev.evidence_id for ev, _ in contra}),
        "missing_evidence": [*missing, *(f"{c.tool_name} {c.arguments}" for c in suggestions)][:8],
        "independent_sources": sorted(any_sources),
        "explanation": ". ".join(explanation_parts),
    })


def rank_key(h: HypothesisState, dominant_service: str | None = None) -> tuple[int, int, int, int]:
    return (
        VERIFICATION_RANK[h.verification],
        RULES[h.category].specificity,
        len(h.independent_sources),
        1 if h.service == dominant_service else 0,
    )


def dominant_trace_service(evidence: list[EvidenceRecord]) -> str | None:
    for ev in evidence:
        for sig in ev.signals:
            if sig.kind == K.SLOW_SPAN_DOMINANT and sig.strength == "strong":
                return sig.service
    return None


def select_root_cause(hypotheses: list[HypothesisState], evidence: list[EvidenceRecord]) -> HypothesisState | None:
    dominant = dominant_trace_service(evidence)
    verified = [h for h in hypotheses if h.status == "verified"]
    if not verified:
        return None
    return max(verified, key=lambda h: rank_key(h, dominant))


def needs_more_evidence(hypotheses: list[HypothesisState], evidence: list[EvidenceRecord],
                        executed: set[tuple[str, ...]], round_no: int, max_rounds: int, budget_left: int,
                        affected: str) -> tuple[bool, list[PlannedToolCall]]:
    """Deterministic loop control: continue only while useful, unexecuted checks remain."""
    if round_no >= max_rounds or budget_left <= 0:
        return False, []
    best = select_root_cause(hypotheses, evidence)
    active = [h for h in hypotheses if h.status != "rejected"]
    suggestions: list[PlannedToolCall] = []
    if best is not None and best.verification == Verification.HIGH and RULES[best.category].specificity >= 2:
        return False, []
    focus = best.service if best is not None else (dominant_trace_service(evidence) or affected)
    # Explanatory gap: a generic latency/error finding without a checked mechanism.
    mechanism_probes = [
        HypothesisState(category=C.DB_POOL_CONTENTION, service=focus, origin="rule", description="probe"),
        HypothesisState(category=C.MEMORY_PRESSURE, service=focus, origin="rule", description="probe"),
        HypothesisState(category=C.DEPLOYMENT_REGRESSION, service=focus, origin="rule", description="probe"),
    ]
    ranked = sorted(active, key=lambda x: rank_key(x), reverse=True)
    # 1) unconfirmed specific mechanisms (they could still become the root cause)
    for h in ranked:
        if RULES[h.category].specificity >= 2 and h.verification != Verification.HIGH:
            suggestions.extend(suggested_checks(h, executed))
    # 2) explanatory gap: probe mechanisms of the focus service
    if best is None or RULES[best.category].specificity < 2:
        for probe in mechanism_probes:
            suggestions.extend(suggested_checks(probe, executed)[:1])
    # 3) remaining checks for generic hypotheses
    for h in ranked[:3]:
        if RULES[h.category].specificity < 2:
            suggestions.extend(suggested_checks(h, executed))
    if focus == "payment-service" or "payment-worker" in {h.service for h in active}:
        probe = HypothesisState(category=C.QUEUE_BACKLOG, service="payment-worker", origin="rule",
                                description="probe")
        suggestions.extend(suggested_checks(probe, executed)[:1])
    unique: dict[str, PlannedToolCall] = {}
    for s in suggestions:
        unique.setdefault(_signature(s), s)
    picked = list(unique.values())
    return bool(picked), picked
