"""Structured incident report assembly and evidence-reference validation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.schemas.agent import (
    HypothesisCategory,
    HypothesisState,
    InvestigationState,
    LLMReportNarrative,
)
from app.schemas.evidence import PRIMARY_SOURCES, EvidenceRecord, SourceType

INSUFFICIENT = "Insufficient evidence to determine the root cause."
C = HypothesisCategory

REMEDIATION: dict[HypothesisCategory, list[str]] = {
    C.SERVICE_LATENCY_REGRESSION: [
        "Inspect the slowest operation in {service} identified in the traces and its downstream call.",
        "Check timeouts, retries and circuit-breaker settings for calls into {service}.",
        "If an external dependency of {service} is slow, consider failing fast or degrading gracefully.",
    ],
    C.DB_POOL_CONTENTION: [
        "Find long-running transactions in {service} that hold pooled connections (hold time per request).",
        "Shorten transaction scope / move non-DB work (I/O, sleeps, external calls) outside transactions.",
        "Only after review: adjust pool size/overflow within PostgreSQL max_connections, and add statement timeouts.",
    ],
    C.MEMORY_PRESSURE: [
        "Capture a heap/allocation profile of {service} before restarting it.",
        "Identify the allocation growth source and set memory limits/alerts on RSS.",
    ],
    C.QUEUE_BACKLOG: [
        "Check why the {service} consumer is not consuming (paused, crashed, blocked) and restore consumption.",
        "Watch XPENDING / consumer lag drain; scale consumers if throughput is insufficient.",
    ],
    C.DEPLOYMENT_REGRESSION: [
        "Diff the suspect {service} release against the previous version (focus on the slow path seen in traces).",
        "Consider a rollback or canary comparison of {service} after human review; do not assume causation.",
    ],
    C.DEPENDENCY_FAILURE: [
        "Restore availability of {service} (check its health checks and dependencies).",
        "Review error handling and retry/timeout policies of callers of {service}.",
    ],
}

VERIFY_STEPS: dict[HypothesisCategory, list[str]] = {
    C.SERVICE_LATENCY_REGRESSION: ["p95 latency of {service} and its callers returns to baseline.",
                                   "Slow-trace share attributed to {service} drops."],
    C.DB_POOL_CONTENTION: ["db_pool_utilization for {service} stays below 80% at peak.",
                           "p95 connection-acquire wait returns to baseline; no db_pool_timeout log events."],
    C.MEMORY_PRESSURE: ["RSS of {service} returns to its baseline and stays flat.",
                        "No memory_high_watermark log events."],
    C.QUEUE_BACKLOG: ["Consumer lag and oldest-unprocessed age fall to near zero.",
                      "Settlement delay histogram returns to baseline."],
    C.DEPLOYMENT_REGRESSION: ["After rollback/fix, latency and error rate of {service} return to baseline.",
                              "Traces no longer show the regressed code path."],
    C.DEPENDENCY_FAILURE: ["Health checks for {service} report ok.", "5xx error ratio returns to baseline."],
}


def _ev_brief(ev: EvidenceRecord) -> dict[str, Any]:
    return {"evidence_id": ev.evidence_id, "source_type": ev.source_type.value, "service": ev.service_name,
            "summary": ev.summary, "source_reference": ev.source_reference,
            "observed_at": ev.observed_at.isoformat()}


def build_report(state: InvestigationState, root: HypothesisState | None, timeline: list[dict[str, Any]],
                 narrative: LLMReportNarrative | None, mode: str, model: str | None,
                 started_at: datetime, detection_time: datetime) -> dict[str, Any]:
    by_id = {e.evidence_id: e for e in state.collected_evidence}
    alternatives = [h for h in state.all_hypotheses() if root is None or h.key != root.key]
    supporting = [by_id[i] for i in (root.supporting_evidence_ids if root else []) if i in by_id]
    contradicting = [by_id[i] for i in (root.contradicting_evidence_ids if root else []) if i in by_id]
    service = root.service if root else state.affected_service
    affected = list(dict.fromkeys([state.affected_service, *([root.service] if root else []),
                                   *(e.service_name for e in supporting if e.service_name)]))
    deployments = [
        {**_ev_brief(e), "note": "temporal correlation only - not proof of causation",
         "within_correlation_window": e.relevant_fields.get("within_correlation_window")}
        for e in state.collected_evidence if e.source_type == SourceType.DEPLOYMENT
        and "deployment_timestamp" in e.relevant_fields
    ]
    metrics = [
        {"evidence_id": e.evidence_id, "service": e.service_name, "metric": e.relevant_fields.get("metric"),
         "unit": e.relevant_fields.get("unit"), "values": e.relevant_fields.get("values", []),
         "baseline_mean": e.relevant_fields.get("baseline_mean"),
         "incident_mean": e.relevant_fields.get("incident_mean"), "summary": e.summary}
        for e in state.collected_evidence if e.source_type == SourceType.PROMETHEUS
        and (e.evidence_id in {x.evidence_id for x in supporting} or e.service_name == service)
    ][:8]
    logs = [
        {"evidence_id": e.evidence_id, **sample}
        for e in state.collected_evidence if e.source_type == SourceType.LOKI
        for sample in e.relevant_fields.get("samples", [])[:5]
    ][:15]
    traces = sorted({tid for e in state.collected_evidence if e.source_type == SourceType.TEMPO
                     for tid in e.relevant_fields.get("trace_ids", [])})
    failed_tools = list(dict.fromkeys(f"{t.tool_name}: {t.error}" for t in state.executed_tools
                                      if t.status == "failed"))

    if root is not None:
        cat_text = {"service": service}
        root_summary = (f"{root.description}. Verification {root.verification.value}: {root.explanation}.")
        remediation = [r.format(**cat_text) for r in REMEDIATION[root.category]]
        verify_steps = [v.format(**cat_text) for v in VERIFY_STEPS[root.category]]
        title = f"{state.incident_title}: probable {root.category.value.replace('_', ' ')} in {service}"
    else:
        root_summary, remediation = INSUFFICIENT, ["Collect more telemetry for the incident window and re-run."]
        verify_steps, title = [], f"{state.incident_title}: root cause undetermined"
    uncertainty = []
    if root is not None:
        uncertainty += [f"Not observed for the root cause: {m}" for m in root.missing_evidence[:3]]
        if root.category == C.DEPLOYMENT_REGRESSION:
            uncertainty.append("Deployment timing establishes correlation, not causation; confirm via rollback "
                               "or canary comparison.")
    uncertainty += [f"Tool failure: {f}" for f in failed_tools[:4]]
    uncertainty += [f"Alternative not excluded: {h.description} ({h.verification.value})"
                    for h in alternatives if h.status in ("verified", "candidate", "unverified")
                    and h.verification.value in ("MEDIUM", "LOW")][:3]
    if any(e.source_type == SourceType.SERVICE_HEALTH for e in state.collected_evidence):
        uncertainty.append("Health probes reflect the state at investigation time, not necessarily during "
                           "the incident.")

    narrative_source = "deterministic"
    if narrative is not None:
        narrative_source = "llm"
        title = narrative.title or title
        if root is not None:
            root_summary = narrative.root_cause_summary
        remediation = narrative.remediation or remediation
        verify_steps = narrative.verification_steps or verify_steps
        uncertainty = list(dict.fromkeys([*narrative.remaining_uncertainty, *uncertainty]))

    references = sorted({*(e.evidence_id for e in supporting), *(e.evidence_id for e in contradicting),
                         *(narrative.cited_evidence_ids if narrative else [])})
    now = datetime.now(UTC)
    return {
        "title": title,
        "incident_description": state.incident_description,
        "severity": state.severity,
        "affected_services": affected,
        "detection_time": detection_time.isoformat(),
        "investigation_window": {"start": state.start_time.isoformat(), "end": state.end_time.isoformat()},
        "investigation_started_at": started_at.isoformat(),
        "investigation_duration_seconds": round((now - started_at).total_seconds(), 1),
        "root_cause": ({"category": root.category.value, "service": root.service, "summary": root_summary,
                        "verification": root.verification.value, "explanation": root.explanation,
                        "origin": root.origin} if root else None),
        "verdict": root_summary if root else INSUFFICIENT,
        "verification_category": root.verification.value if root else "UNVERIFIED",
        "supporting_evidence": [_ev_brief(e) for e in supporting],
        "contradicting_evidence": [_ev_brief(e) for e in contradicting],
        "alternative_hypotheses": [
            {"category": h.category.value, "service": h.service, "description": h.description,
             "status": h.status, "verification": h.verification.value, "explanation": h.explanation,
             "origin": h.origin} for h in alternatives],
        "timeline": timeline,
        "deployment_correlations": deployments,
        "metrics": metrics,
        "log_excerpts": logs,
        "trace_ids": traces,
        "recommended_remediation": remediation,
        "remediation_note": "Recommendations are for human review. OpsLens is read-only and applied no changes.",
        "post_remediation_verification": verify_steps,
        "remaining_uncertainty": uncertainty,
        "evidence_references": references,
        "narrative_source": narrative_source,
        "agent_mode": mode,
        "model": model,
        "rejected_references": [],
    }


def validate_report(report: dict[str, Any], evidence: list[EvidenceRecord]) -> tuple[dict[str, Any], list[str]]:
    """Remove references to unknown evidence ids; a root cause without any primary-source
    reference is downgraded to 'insufficient evidence'."""
    known = {e.evidence_id: e for e in evidence}
    rejected: list[str] = []

    def keep(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for item in items:
            if item.get("evidence_id") in known:
                out.append(item)
            else:
                rejected.append(str(item.get("evidence_id")))
        return out

    report["supporting_evidence"] = keep(report["supporting_evidence"])
    report["contradicting_evidence"] = keep(report["contradicting_evidence"])
    refs: list[str] = []
    for ref in report["evidence_references"]:
        (refs if ref in known else rejected).append(ref)
    report["evidence_references"] = refs
    report["rejected_references"] = sorted(set(rejected))
    if report["root_cause"] is not None:
        primary = [i["evidence_id"] for i in report["supporting_evidence"]
                   if known[i["evidence_id"]].source_type in PRIMARY_SOURCES]
        if not primary:
            report["root_cause"] = None
            report["verdict"] = INSUFFICIENT
            report["verification_category"] = "UNVERIFIED"
            report["remaining_uncertainty"].insert(0, "Root cause dropped: no primary-source evidence reference.")
    return report, report["rejected_references"]
