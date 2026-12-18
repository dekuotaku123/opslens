"""Deterministic numeric analysis used by diagnostic tools.

All arithmetic, comparisons and anomaly thresholds live here (never in the LLM).
"""

from __future__ import annotations

import base64
import binascii
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from app.diagnostics.metric_templates import MetricName
from app.schemas.evidence import Signal, SignalKind

MB = 1024 * 1024


# --------------------------------------------------------------------------- series statistics
def _finite(values: list[float]) -> list[float]:
    return [v for v in values if math.isfinite(v)]


def series_stats(points: list[tuple[float, float]], split_ts: float) -> dict[str, Any]:
    """Split a time series at the incident start and summarise both halves."""
    baseline = _finite([v for ts, v in points if ts < split_ts])
    incident = _finite([v for ts, v in points if ts >= split_ts])

    def mean(xs: list[float]) -> float | None:
        return sum(xs) / len(xs) if xs else None

    stats: dict[str, Any] = {
        "baseline_mean": mean(baseline),
        "baseline_max": max(baseline) if baseline else None,
        "incident_mean": mean(incident),
        "incident_max": max(incident) if incident else None,
        "incident_first": incident[0] if incident else None,
        "incident_last": incident[-1] if incident else None,
        "baseline_samples": len(baseline),
        "incident_samples": len(incident),
    }
    bm, im = stats["baseline_mean"], stats["incident_mean"]
    stats["change_ratio"] = (im / bm) if (bm and im is not None and bm > 0) else None
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in stats.items()}


def _fmt(metric: MetricName, value: float | None) -> str:
    if value is None:
        return "n/a"
    if metric in (MetricName.ERROR_RATE, MetricName.DB_POOL_UTILIZATION):
        return f"{value * 100:.1f}%"
    if metric == MetricName.MEMORY_RSS:
        return f"{value / MB:.0f} MB"
    if metric == MetricName.REQUEST_RATE:
        return f"{value:.2f} req/s"
    if metric in (MetricName.QUEUE_BACKLOG, MetricName.QUEUE_PENDING):
        return f"{value:.0f} msgs"
    return f"{value * 1000:.0f} ms"


def describe(metric: MetricName, stats: dict[str, Any]) -> str:
    ratio = stats.get("change_ratio")
    ratio_txt = f" ({ratio:.1f}x baseline)" if ratio else ""
    return (
        f"{metric.value}: baseline {_fmt(metric, stats['baseline_mean'])}, incident mean "
        f"{_fmt(metric, stats['incident_mean'])}, max {_fmt(metric, stats['incident_max'])}{ratio_txt}"
    )


def classify_metric(metric: MetricName, service: str, stats: dict[str, Any]) -> list[Signal]:
    """Threshold rules (documented in docs/AGENT_DESIGN.md)."""
    b, i, imax = stats["baseline_mean"], stats["incident_mean"], stats["incident_max"]
    if i is None:
        return []
    detail = describe(metric, stats)

    def sig(kind: SignalKind, strong: bool) -> list[Signal]:
        return [Signal(kind=kind, service=service, strength="strong" if strong else "weak", detail=detail)]

    if metric in (MetricName.LATENCY_P50, MetricName.LATENCY_P95, MetricName.LATENCY_P99):
        if b is not None and b > 0:
            if i >= max(2 * b, b + 0.1) and i >= 0.25:
                return sig(SignalKind.LATENCY_ELEVATED, i >= 3 * b)
            if i < 1.5 * b or i < 0.25:
                return sig(SignalKind.LATENCY_NORMAL, True)
            return []
        if i >= 1.0:
            return sig(SignalKind.LATENCY_ELEVATED, False)
        return sig(SignalKind.LATENCY_NORMAL, False) if i < 0.25 else []
    if metric == MetricName.ERROR_RATE:
        base = b or 0.0
        if i >= 0.05 and i >= 2 * base + 0.02:
            return sig(SignalKind.ERROR_RATE_ELEVATED, i >= 0.10)
        if i < 0.02:
            return sig(SignalKind.ERROR_RATE_NORMAL, True)
        return []
    if metric == MetricName.REQUEST_RATE:
        if b and b > 0.2 and i < 0.5 * b:
            return sig(SignalKind.TRAFFIC_DROPPED, False)
        return []
    if metric == MetricName.MEMORY_RSS:
        if b and imax is not None and imax >= 1.5 * b and imax - b >= 64 * MB:
            return sig(SignalKind.MEMORY_ELEVATED, imax >= 2 * b)
        if b and imax is not None and imax < 1.2 * b:
            return sig(SignalKind.MEMORY_NORMAL, True)
        return []
    if metric == MetricName.DB_POOL_UTILIZATION:
        if i >= 0.8:
            return sig(SignalKind.POOL_SATURATED, True)
        if imax is not None and imax >= 0.9:
            return sig(SignalKind.POOL_SATURATED, False)
        if imax is not None and imax < 0.6:
            return sig(SignalKind.POOL_NORMAL, True)
        return []
    if metric == MetricName.DB_POOL_WAIT_P95:
        base = b or 0.0
        if i >= 0.1 and i >= 5 * max(base, 0.001):
            return sig(SignalKind.POOL_WAIT_ELEVATED, i >= 0.5)
        if i < 0.05:
            return sig(SignalKind.POOL_NORMAL, False)
        return []
    if metric in (MetricName.QUEUE_BACKLOG, MetricName.QUEUE_PENDING):
        first = stats.get("incident_first") or 0
        last = stats.get("incident_last") or 0
        growing = last > first
        if imax is not None and imax >= 50 and (growing or (b is not None and imax >= 10 * max(b, 1))):
            return sig(SignalKind.QUEUE_BACKLOG_GROWING, imax >= 200)
        if imax is not None and imax < 10:
            return sig(SignalKind.QUEUE_NORMAL, True)
        return []
    if metric == MetricName.QUEUE_OLDEST_AGE:
        if imax is not None and imax >= 30:
            return sig(SignalKind.QUEUE_BACKLOG_GROWING, imax >= 60)
        if imax is not None and imax < 5:
            return sig(SignalKind.QUEUE_NORMAL, False)
        return []
    if metric == MetricName.WORKER_PROCESSING_P95:
        if b and i >= max(2 * b, b + 0.1):
            return sig(SignalKind.WORKER_PROCESSING_SLOW, i >= 3 * b)
        return []
    return []


def downsample(points: list[tuple[float, float]], max_points: int = 30) -> list[list[float]]:
    finite = [(ts, v) for ts, v in points if math.isfinite(v)]
    if len(finite) <= max_points:
        return [[round(ts), round(v, 6)] for ts, v in finite]
    step = len(finite) / max_points
    return [[round(finite[int(k * step)][0]), round(finite[int(k * step)][1], 6)] for k in range(max_points)]


# --------------------------------------------------------------------------- traces
_HEX_ID = re.compile(r"^[0-9a-f]{16}$|^[0-9a-f]{32}$")


def normalize_id(value: str | None) -> str | None:
    """Tempo's OTLP JSON may encode IDs as hex or base64 (protobuf bytes)."""
    if not value:
        return None
    low = value.lower()
    if _HEX_ID.match(low):
        return low
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return low
    return raw.hex() if raw and any(raw) else None


@dataclass
class SpanRec:
    trace_id: str
    span_id: str
    parent_id: str | None
    service: str
    name: str
    kind: str
    start_ns: int
    end_ns: int
    error: bool
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ns(self) -> int:
        return max(0, self.end_ns - self.start_ns)


def _attr_value(value: dict[str, Any]) -> Any:
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value:
            return value[key]
    return None


_KEEP_ATTRS = {
    "http.route", "http.status_code", "http.response.status_code", "db.system", "db.pool.wait_ms",
    "deployment.version", "fraud.rule", "messaging.system", "messaging.destination.name",
    "payment.provider.duration_ms", "peer.service", "db.statement",
}


def parse_otlp_trace(payload: dict[str, Any]) -> list[SpanRec]:
    root = payload.get("trace", payload)
    batches = root.get("resourceSpans") or root.get("batches") or []
    spans: list[SpanRec] = []
    for batch in batches:
        resource_attrs = {a["key"]: _attr_value(a.get("value", {})) for a in batch.get("resource", {}).get(
            "attributes", [])}
        service = str(resource_attrs.get("service.name", "unknown"))
        scopes = batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []
        for scope in scopes:
            for raw in scope.get("spans", []):
                attrs = {a["key"]: _attr_value(a.get("value", {})) for a in raw.get("attributes", [])}
                status = raw.get("status", {}) or {}
                code = status.get("code")
                spans.append(
                    SpanRec(
                        trace_id=normalize_id(raw.get("traceId")) or "",
                        span_id=normalize_id(raw.get("spanId")) or "",
                        parent_id=normalize_id(raw.get("parentSpanId")),
                        service=service,
                        name=str(raw.get("name", ""))[:120],
                        kind=str(raw.get("kind", "")),
                        start_ns=int(raw.get("startTimeUnixNano", 0)),
                        end_ns=int(raw.get("endTimeUnixNano", 0)),
                        error=code in (2, "STATUS_CODE_ERROR"),
                        attributes={k: (str(v)[:120] if isinstance(v, str) else v)
                                    for k, v in attrs.items() if k in _KEEP_ATTRS},
                    )
                )
    return spans


def _union_length(intervals: list[tuple[int, int]]) -> int:
    total, cur_s, cur_e = 0, None, None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None and cur_s is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None and cur_s is not None:
        total += cur_e - cur_s
    return total


def _is_db_span(span: SpanRec) -> bool:
    return span.attributes.get("db.system") is not None and span.name != "db.connection.acquire"


def analyze_trace(spans: list[SpanRec]) -> dict[str, Any]:
    """Exclusive (self) time per service and per span name; DB fan-out; pool waits."""
    if not spans:
        return {}
    by_id = {s.span_id: s for s in spans}
    children: dict[str, list[SpanRec]] = defaultdict(list)
    for s in spans:
        if s.parent_id and s.parent_id in by_id:
            children[s.parent_id].append(s)
    roots = [s for s in spans if not s.parent_id or s.parent_id not in by_id]
    root = max(roots, key=lambda s: s.duration_ns) if roots else spans[0]
    excl_service: dict[str, int] = defaultdict(int)
    excl_op: dict[tuple[str, str], int] = defaultdict(int)
    db_count: dict[str, int] = defaultdict(int)
    db_time: dict[str, int] = defaultdict(int)
    acquire_time: dict[str, int] = defaultdict(int)
    for s in spans:
        clipped = [
            (max(c.start_ns, s.start_ns), min(c.end_ns, s.end_ns))
            for c in children.get(s.span_id, [])
            if c.end_ns > s.start_ns and c.start_ns < s.end_ns
        ]
        exclusive = max(0, s.duration_ns - _union_length(clipped))
        excl_service[s.service] += exclusive
        excl_op[(s.service, s.name)] += exclusive
        if _is_db_span(s):
            db_count[s.service] += 1
            db_time[s.service] += s.duration_ns
        if s.name == "db.connection.acquire":
            acquire_time[s.service] += s.duration_ns
    total_excl = sum(excl_service.values()) or 1
    top_ops = sorted(excl_op.items(), key=lambda kv: kv[1], reverse=True)[:5]
    return {
        "trace_id": root.trace_id,
        "root_service": root.service,
        "root_name": root.name,
        "duration_ms": round(root.duration_ns / 1e6, 1),
        "span_count": len(spans),
        "error_spans": sum(1 for s in spans if s.error),
        "error_spans_by_service": {svc: sum(1 for s in spans if s.error and s.service == svc)
                                   for svc in {s.service for s in spans if s.error}},
        "exclusive_ms_by_service": {k: round(v / 1e6, 1) for k, v in excl_service.items()},
        "exclusive_share_by_service": {k: round(v / total_excl, 3) for k, v in excl_service.items()},
        "top_operations": [
            {"service": svc, "name": name, "exclusive_ms": round(v / 1e6, 1)} for (svc, name), v in top_ops
        ],
        "db_spans_by_service": dict(db_count),
        "db_ms_by_service": {k: round(v / 1e6, 1) for k, v in db_time.items()},
        "pool_acquire_ms_by_service": {k: round(v / 1e6, 1) for k, v in acquire_time.items()},
        "versions": sorted({str(s.attributes["deployment.version"]) for s in spans
                            if "deployment.version" in s.attributes}),
    }


def trace_signals(analyses: list[dict[str, Any]], mode: str) -> list[Signal]:
    """Aggregate per-trace analyses into signals (majority rules across traces)."""
    analyses = [a for a in analyses if a]
    if not analyses:
        return []
    n = len(analyses)
    signals: list[Signal] = []
    dominant_counts: dict[str, int] = defaultdict(int)
    share_sum: dict[str, float] = defaultdict(float)
    for a in analyses:
        shares = a["exclusive_share_by_service"]
        top = max(shares.items(), key=lambda kv: kv[1])
        dominant_counts[top[0]] += 1
        for svc, sh in shares.items():
            share_sum[svc] += sh
    service, count = max(dominant_counts.items(), key=lambda kv: kv[1])
    avg_share = share_sum[service] / n
    top_op = next((op for a in analyses for op in a["top_operations"] if op["service"] == service), None)
    op_txt = f"; top operation '{top_op['name']}'" if top_op else ""
    if count / n >= 0.5 and avg_share >= 0.4:
        signals.append(Signal(
            kind=SignalKind.SLOW_SPAN_DOMINANT, service=service,
            strength="strong" if avg_share >= 0.5 else "weak",
            detail=f"{service} owns {avg_share * 100:.0f}% of exclusive time in {count}/{n} sampled traces{op_txt}",
        ))
    for svc in {s for a in analyses for s in a["db_spans_by_service"]}:
        counts = [a["db_spans_by_service"].get(svc, 0) for a in analyses]
        db_ms = [a["db_ms_by_service"].get(svc, 0.0) for a in analyses]
        excl = [a["exclusive_ms_by_service"].get(svc, 0.0) for a in analyses]
        avg_count = sum(counts) / n
        db_share = sum(db_ms) / max(sum(excl), 1e-6)
        if avg_count >= 6 and db_share >= 0.4:
            signals.append(Signal(
                kind=SignalKind.DB_QUERY_FANOUT, service=svc, strength="strong",
                detail=f"{svc} issues {avg_count:.0f} DB queries per trace on average (N+1 pattern suspected)",
            ))
    for svc in {s for a in analyses for s in a["pool_acquire_ms_by_service"]}:
        acq = [a["pool_acquire_ms_by_service"].get(svc, 0.0) for a in analyses]
        durations = [a["duration_ms"] for a in analyses]
        avg_acq = sum(acq) / n
        share = sum(acq) / max(sum(durations), 1e-6)
        if avg_acq >= 200 or share >= 0.3:
            signals.append(Signal(
                kind=SignalKind.POOL_ACQUIRE_SLOW, service=svc, strength="strong" if avg_acq >= 500 else "weak",
                detail=f"{svc} spends {avg_acq:.0f} ms per trace waiting for a pooled DB connection",
            ))
    if mode == "errors":
        err_services: dict[str, int] = defaultdict(int)
        for a in analyses:
            for svc in a.get("error_spans_by_service", {}):
                err_services[svc] += 1
        for svc, c in err_services.items():
            signals.append(Signal(kind=SignalKind.ERROR_TRACES, service=svc, strength="strong" if c >= 2 else "weak",
                                  detail=f"{c}/{n} sampled traces contain error spans"))
    return signals
