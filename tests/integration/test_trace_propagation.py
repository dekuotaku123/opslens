"""OpenTelemetry verification without Tempo: spawns the four real services with
OTLP export pointed at an in-test OTLP/HTTP receiver that decodes the protobuf
payloads. Verifies HTTP + Redis-stream context propagation, DB/Redis spans,
span attributes, and trace-correlated log export.

This verifies the services' instrumentation and the OTLP wire format. It does
NOT verify Collector -> Tempo/Loki ingestion (see test_observability_stack.py).
"""

from __future__ import annotations

import gzip
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("opslens_services", reason="services package not installed in this environment")
pb_trace = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
pb_logs = pytest.importorskip("opentelemetry.proto.collector.logs.v1.logs_service_pb2")

SHOP_DB = os.getenv("SHOP_DATABASE_URL")
REDIS = os.getenv("SHOP_REDIS_URL", "redis://127.0.0.1:6379/0")
if not SHOP_DB:
    pytest.skip("SHOP_DATABASE_URL not set", allow_module_level=True)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Collector:
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []
        self.logs: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                if self.path == "/v1/traces":
                    req = pb_trace.ExportTraceServiceRequest()
                    req.ParseFromString(body)
                    outer._add_spans(req)
                    resp = pb_trace.ExportTraceServiceResponse().SerializeToString()
                elif self.path == "/v1/logs":
                    req = pb_logs.ExportLogsServiceRequest()
                    req.ParseFromString(body)
                    outer._add_logs(req)
                    resp = pb_logs.ExportLogsServiceResponse().SerializeToString()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.end_headers()
                self.wfile.write(resp)

        return H

    @staticmethod
    def _attrs(kvs: Any) -> dict[str, Any]:
        out = {}
        for kv in kvs:
            field = kv.value.WhichOneof("value")
            out[kv.key] = getattr(kv.value, field) if field else None
        return out

    def _add_spans(self, req: Any) -> None:
        with self.lock:
            for rs in req.resource_spans:
                service = self._attrs(rs.resource.attributes).get("service.name")
                for ss in rs.scope_spans:
                    for sp in ss.spans:
                        self.spans.append({"service": service, "name": sp.name, "trace_id": sp.trace_id.hex(),
                                           "span_id": sp.span_id.hex(), "parent_id": sp.parent_span_id.hex(),
                                           "kind": sp.kind, "attrs": self._attrs(sp.attributes)})

    def _add_logs(self, req: Any) -> None:
        with self.lock:
            for rl in req.resource_logs:
                service = self._attrs(rl.resource.attributes).get("service.name")
                for sl in rl.scope_logs:
                    for rec in sl.log_records:
                        self.logs.append({"service": service, "trace_id": rec.trace_id.hex(),
                                          "severity": rec.severity_text, "body": rec.body.string_value,
                                          "attrs": self._attrs(rec.attributes)})


@pytest.fixture(scope="module")
def stack() -> Iterator[tuple[Collector, dict[str, str]]]:
    collector = Collector()
    otlp_port = _free_port()
    server = ThreadingHTTPServer(("127.0.0.1", otlp_port), collector.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ports = {name: _free_port() for name in ("user", "payment", "order", "worker")}
    urls = {name: f"http://127.0.0.1:{p}" for name, p in ports.items()}
    stream = f"payments:settlement:otel-test-{os.getpid()}"
    env = {**os.environ, "DATABASE_URL": SHOP_DB, "REDIS_URL": REDIS, "OTEL_ENABLED": "true",
           "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{otlp_port}", "OTEL_BSP_SCHEDULE_DELAY": "300",
           "OTEL_BLRP_SCHEDULE_DELAY": "300", "FAULT_INJECTION_ENABLED": "false", "SETTLEMENT_STREAM": stream,
           "USER_SERVICE_URL": urls["user"], "PAYMENT_SERVICE_URL": urls["payment"]}
    procs = []
    for name, module in (("user", "user_service"), ("payment", "payment_service"), ("order", "order_service"),
                         ("worker", "payment_worker")):
        procs.append(subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "uvicorn", f"opslens_services.{module}.app:app", "--host", "127.0.0.1",
             "--port", str(ports[name]), "--no-access-log"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=Path(__file__).parent))
    try:
        deadline = time.monotonic() + 30
        for url in urls.values():
            while time.monotonic() < deadline:
                try:
                    if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.3)
            else:
                pytest.fail(f"service at {url} did not become healthy")
        yield collector, urls
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(timeout=10)
        server.shutdown()
        import redis as _redis

        _redis.Redis.from_url(REDIS).delete(stream)


def _trace(collector: Collector, trace_id: str) -> list[dict[str, Any]]:
    with collector.lock:
        return [s for s in collector.spans if s["trace_id"] == trace_id]


def test_checkout_trace_spans_all_services_with_correct_parenting(stack: tuple[Collector, dict[str, str]]) -> None:
    collector, urls = stack
    resp = httpx.post(f"{urls['order']}/orders", timeout=20, json={
        "user_id": 11, "items": [{"sku": "SKU-OTEL-1", "quantity": 1, "unit_price_cents": 1234}]})
    assert resp.status_code == 201, resp.text
    deadline = time.monotonic() + 15
    trace_id, spans = None, []
    while time.monotonic() < deadline:
        with collector.lock:
            roots = [s for s in collector.spans if s["service"] == "order-service" and s["name"] == "POST /orders"]
        if roots:
            trace_id = roots[-1]["trace_id"]
            spans = _trace(collector, trace_id)
            if any(s["service"] == "payment-worker" and s["name"] == "payment.settle" for s in spans):
                break
        time.sleep(0.5)
    assert trace_id, "no order-service server span exported"
    services = {s["service"] for s in spans}
    assert services == {"order-service", "user-service", "payment-service", "payment-worker"}, services
    by_id = {s["span_id"]: s for s in spans}
    user_server = next(s for s in spans if s["service"] == "user-service" and s["kind"] == 2)  # SERVER
    assert by_id[user_server["parent_id"]]["service"] == "order-service"  # HTTPX client span -> server span
    pay_server = next(s for s in spans if s["service"] == "payment-service" and s["kind"] == 2)
    assert by_id[pay_server["parent_id"]]["service"] == "order-service"
    settle = next(s for s in spans if s["name"] == "payment.settle")
    assert settle["kind"] == 5  # SPAN_KIND_CONSUMER
    assert by_id[settle["parent_id"]]["service"] == "payment-service"  # context propagated through Redis Stream
    assert any(s["attrs"].get("db.system") == "postgresql" for s in spans if s["service"] == "payment-service")
    assert any("XADD" in s["name"] for s in spans), [s["name"] for s in spans]
    assert any(s["name"] == "payment.provider.authorize" for s in spans)
    assert pay_server["attrs"].get("deployment.version") == "2.4.1"
    assert pay_server["attrs"].get("http.route") == "/payments"


def test_logs_are_exported_with_trace_correlation(stack: tuple[Collector, dict[str, str]]) -> None:
    collector, urls = stack
    httpx.post(f"{urls['order']}/orders", timeout=20, json={
        "user_id": 12, "items": [{"sku": "SKU-OTEL-2", "quantity": 1, "unit_price_cents": 500}]})
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with collector.lock:
            logs = [entry for entry in collector.logs if entry["attrs"].get("event") == "payment_authorized"]
        if logs:
            break
        time.sleep(0.5)
    assert logs, "no payment_authorized log exported over OTLP"
    entry = logs[-1]
    assert entry["service"] == "payment-service" and entry["severity"] == "INFO"
    assert len(entry["trace_id"]) == 32 and set(entry["trace_id"]) != {"0"}
    assert entry["attrs"]["version"] == "2.4.1" and entry["attrs"].get("request_id")
    with collector.lock:
        assert any(s["trace_id"] == entry["trace_id"] for s in collector.spans)


def test_health_and_metrics_endpoints_are_not_traced(stack: tuple[Collector, dict[str, str]]) -> None:
    collector, urls = stack
    for _ in range(3):
        httpx.get(f"{urls['payment']}/health")
        httpx.get(f"{urls['payment']}/metrics")
    time.sleep(1.5)
    with collector.lock:
        names = {s["name"] for s in collector.spans}
    assert not any(n.startswith(("GET /health", "GET /metrics")) for n in names)
