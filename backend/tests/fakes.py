"""Test doubles. Everything here is SYNTHETIC TEST DATA shaped like the documented
Prometheus / Loki / Tempo / service-health / Ollama HTTP responses. It exists so the
*real* tool, parsing, verification and graph code can be exercised without the
observability stack. It is never used by the application."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx

from app.core.config import AgentMode, Settings
from app.diagnostics import catalog
from app.diagnostics.metric_templates import MetricName, render

MB = 1024 * 1024
NORMAL: dict[MetricName, float] = {
    MetricName.REQUEST_RATE: 5.0, MetricName.ERROR_RATE: 0.0, MetricName.LATENCY_P50: 0.03,
    MetricName.LATENCY_P95: 0.08, MetricName.LATENCY_P99: 0.12, MetricName.MEMORY_RSS: 110 * MB,
    MetricName.DB_POOL_UTILIZATION: 0.2, MetricName.DB_POOL_WAIT_P95: 0.002, MetricName.QUEUE_BACKLOG: 0,
    MetricName.QUEUE_PENDING: 0, MetricName.QUEUE_OLDEST_AGE: 0.5, MetricName.WORKER_PROCESSING_P95: 0.01,
}


def settings(**overrides: Any) -> Settings:
    base = dict(database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none",
                diagnostics_database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none",
                agent_mode=AgentMode.DETERMINISTIC_DEMO, prometheus_url="http://prom.test",
                loki_url="http://loki.test", tempo_url="http://tempo.test", user_service_url="http://user.test",
                order_service_url="http://order.test", payment_service_url="http://payment.test",
                payment_worker_url="http://worker.test", ollama_base_url="http://ollama.test")
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


@dataclass
class SpanSpec:
    service: str
    name: str
    start_ms: float
    duration_ms: float
    parent: int | None = None
    attrs: dict[str, Any] = field(default_factory=dict)
    error: bool = False


@dataclass
class FakeTelemetry:
    incident_start: datetime
    incident_end: datetime
    metrics: dict[tuple[str, MetricName], tuple[float, float]] = field(default_factory=dict)
    logs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    traces: list[list[SpanSpec]] = field(default_factory=list)
    health: dict[str, dict[str, Any]] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)  # "prometheus" | "loki" | "tempo"
    requests: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._promql = {render(m, s): (s, m) for s in catalog.SERVICES for m in MetricName}

    # ------------------------------------------------------------- HTTP
    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.requests.append(f"{url.host}{url.path}")
        q = {k: v[0] for k, v in parse_qs(url.query.decode()).items()}
        if url.host == "prom.test":
            if "prometheus" in self.fail:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, json=self._prom(q))
        if url.host == "loki.test":
            if "loki" in self.fail:
                return httpx.Response(503, text="unavailable")
            return httpx.Response(200, json=self._loki(q))
        if url.host == "tempo.test":
            if "tempo" in self.fail:
                return httpx.Response(500, text="boom")
            if url.path == "/api/search":
                return httpx.Response(200, json=self._tempo_search())
            return httpx.Response(200, json=self._tempo_trace(url.path.rsplit("/", 1)[-1]))
        for service, host in (("user-service", "user.test"), ("order-service", "order.test"),
                              ("payment-service", "payment.test"), ("payment-worker", "worker.test")):
            if url.host == host and url.path == "/health":
                body = {"service": service, "status": "ok", "checks": {"postgres": {"status": "ok"}}}
                body.update(self.health.get(service, {}))
                return httpx.Response(200, json=body)
        return httpx.Response(404, text="not found")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def _prom(self, q: dict[str, str]) -> dict[str, Any]:
        service, metric = self._promql[q["query"]]
        baseline, incident = self.metrics.get((service, metric), (NORMAL[metric], NORMAL[metric]))
        start, end, step = float(q["start"]), float(q["end"]), float(q["step"])
        split = self.incident_start.timestamp()
        values, t = [], start
        while t <= end:
            values.append([t, str(baseline if t < split else incident)])
            t += step
        return {"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values}]}}

    def _loki(self, q: dict[str, str]) -> dict[str, Any]:
        query = q["query"]
        service = query.split('service_name="')[1].split('"')[0]
        entries = self.logs.get(service, [])
        if "event=~" in query:
            allowed = query.split('event=~"')[1].split('"')[0].split("|")
            entries = [e for e in entries if e["event"] in allowed]
        streams = []
        for i, e in enumerate(entries):
            ts = int((self.incident_start + timedelta(seconds=5 + i)).timestamp() * 1e9)
            meta = {"event": e["event"], "severity_text": e.get("level", "WARN"),
                    "version": e.get("version", "2.4.1"), "trace_id": "ab" * 16}
            if "downstream" in e:
                meta["downstream"] = e["downstream"]
            streams.append({"stream": {"service_name": service},
                            "values": [[str(ts), e.get("message", e["event"]), {"structuredMetadata": meta}]]})
        return {"status": "success", "data": {"resultType": "streams", "result": streams}}

    def _tempo_search(self) -> dict[str, Any]:
        return {"traces": [{"traceID": f"{i + 1:032x}", "rootServiceName": t[0].service,
                            "durationMs": int(max(s.start_ms + s.duration_ms for s in t))}
                           for i, t in enumerate(self.traces)]}

    def _tempo_trace(self, trace_id: str) -> dict[str, Any]:
        idx = int(trace_id, 16) - 1
        spans = self.traces[idx]
        base_ns = int(self.incident_start.timestamp() * 1e9) + 10**9
        tid = base64.b64encode(bytes.fromhex(trace_id.zfill(32))).decode()
        by_service: dict[str, list[dict[str, Any]]] = {}
        for i, sp in enumerate(spans):
            raw: dict[str, Any] = {
                "traceId": tid, "spanId": base64.b64encode((i + 1).to_bytes(8, "big")).decode(),
                "name": sp.name, "kind": "SPAN_KIND_SERVER" if sp.parent is None else "SPAN_KIND_INTERNAL",
                "startTimeUnixNano": str(base_ns + int(sp.start_ms * 1e6)),
                "endTimeUnixNano": str(base_ns + int((sp.start_ms + sp.duration_ms) * 1e6)),
                "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in sp.attrs.items()],
                "status": {"code": "STATUS_CODE_ERROR"} if sp.error else {},
            }
            if sp.parent is not None:
                raw["parentSpanId"] = base64.b64encode((sp.parent + 1).to_bytes(8, "big")).decode()
            by_service.setdefault(sp.service, []).append(raw)
        return {"trace": {"resourceSpans": [
            {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": svc}}]},
             "scopeSpans": [{"spans": spans_}]} for svc, spans_ in by_service.items()]}}


class FakeReadonlySessions:
    """Mimics async_sessionmaker for the deployment tool's single SELECT."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def __call__(self) -> FakeReadonlySessions:
        return self

    async def __aenter__(self) -> FakeReadonlySessions:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def execute(self, statement: Any, params: dict[str, Any]) -> Any:
        rows = [r for r in self.rows if params["since"] <= r["deployment_timestamp"] <= params["until"]
                and ("svc" not in params or r["service_name"] == params["svc"])]

        class Result:
            def mappings(self_inner) -> Any:
                class M:
                    def all(self_m) -> list[dict[str, Any]]:
                        return rows
                return M()

        return Result()


def checkout_trace(payment_ms: float, extra_payment_spans: list[SpanSpec] | None = None,
                   order_self_ms: float = 15) -> list[SpanSpec]:
    """order-service -> user-service, payment-service (provider authorise + insert)."""
    spans = [
        SpanSpec("order-service", "POST /orders", 0, order_self_ms + 20 + payment_ms),
        SpanSpec("user-service", "GET /users/{user_id}", 2, 12, parent=0),
        SpanSpec("payment-service", "POST /payments", order_self_ms + 5, payment_ms, parent=0),
        SpanSpec("payment-service", "payment.provider.authorize", order_self_ms + 6, payment_ms - 20, parent=2),
        SpanSpec("payment-service", "INSERT shop", order_self_ms + payment_ms - 12, 4, parent=2,
                 attrs={"db.system": "postgresql"}),
    ]
    spans.extend(extra_payment_spans or [])
    return spans


# ------------------------------------------------------------------ fake Ollama (protocol level)
def ollama_chat_stream(content: str, tool_calls: list[dict[str, Any]] | None = None) -> bytes:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    first = {"model": "qwen3.5:4b", "created_at": "2026-01-01T00:00:00Z", "message": message, "done": False}
    last = {"model": "qwen3.5:4b", "created_at": "2026-01-01T00:00:01Z",
            "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
            "total_duration": 1, "load_duration": 1, "prompt_eval_count": 1, "prompt_eval_duration": 1,
            "eval_count": 1, "eval_duration": 1}
    return (json.dumps(first) + "\n" + json.dumps(last) + "\n").encode()


class FakeOllama:
    """Serves scripted /api/chat replies in Ollama's NDJSON streaming format."""

    def __init__(self, replies: list[str | dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            self.requests.append(json.loads(request.content))
            reply = self.replies.pop(0) if self.replies else "{}"
            if isinstance(reply, dict):
                return httpx.Response(200, content=ollama_chat_stream("", reply["tool_calls"]))
            return httpx.Response(200, content=ollama_chat_stream(reply))
        return httpx.Response(404, json={"error": "not found"})
