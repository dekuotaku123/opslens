"""End-to-end: every step of the demo flow executed explicitly through public APIs.

infrastructure -> services -> traffic -> fault -> telemetry change -> incident ->
investigation -> tool execution -> evidence -> report -> references -> stop -> recovery
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime

import httpx
import pytest

from tests.conftest import API, LOKI, PROMETHEUS, SERVICES, TEMPO, checkout, require, wait_until

V1 = f"{API}/api/v1"
MODE = os.getenv("OPSLENS_SCENARIO_MODE", "deterministic_demo")
P95 = ('histogram_quantile(0.95, sum by (le) (rate(http_server_request_duration_seconds_bucket'
       '{service="payment-service"}[1m])))')


def prom_value(http: httpx.Client) -> float:
    res = http.get(f"{PROMETHEUS}/api/v1/query", params={"query": P95}).json()["data"]["result"]
    try:
        return float(res[0]["value"][1])
    except (IndexError, ValueError):
        return 0.0


def background_traffic(stop: threading.Event) -> None:
    with httpx.Client(timeout=20) as client:
        while not stop.is_set():
            try:
                checkout(client, user_id=int(time.time()) % 49 + 1)
            except httpx.HTTPError:
                pass
            time.sleep(0.25)


def test_end_to_end(http: httpx.Client) -> None:
    # 1-2: infrastructure and services
    for url, name in ((f"{PROMETHEUS}/-/ready", "Prometheus"), (f"{LOKI}/ready", "Loki"), (f"{TEMPO}/ready", "Tempo"),
                      (f"{V1}/health", "backend")):
        require(url, name)
    for name, url in SERVICES.items():
        require(f"{url}/health", name)
    if not http.get(f"{V1}/scenarios").json()["fault_injection_enabled"]:
        pytest.skip("fault injection disabled")
    stop = threading.Event()
    worker = threading.Thread(target=background_traffic, args=(stop,), daemon=True)
    try:
        # 3: traffic + baseline
        worker.start()
        time.sleep(70)
        baseline = prom_value(http)
        # 4: activate scenario
        assert http.post(f"{V1}/scenarios/payment-latency/start", json={"duration_seconds": 300}).status_code == 201
        fault_start = datetime.now(UTC)
        # 5: telemetry changes
        assert wait_until(lambda: prom_value(http) > max(baseline * 2, 0.5), timeout=120, interval=5), \
            "p95 did not rise in Prometheus"
        # 6-7: incident + investigation
        inc = http.post(f"{V1}/incidents", json={
            "title": "E2E checkout latency", "description": "Checkout p95 latency spiked.",
            "affected_service": "order-service", "severity": "high",
            "start_time": fault_start.isoformat(), "end_time": datetime.now(UTC).isoformat()}).json()
        assert http.post(f"{V1}/incidents/{inc['id']}/investigate", json={"mode": MODE}).status_code == 202
        assert wait_until(lambda: http.get(f"{V1}/incidents/{inc['id']}/investigation").json()["investigation"]
                          ["status"] in ("completed", "failed"), timeout=900, interval=3)
        inv = http.get(f"{V1}/incidents/{inc['id']}/investigation").json()["investigation"]
        assert inv["status"] == "completed", inv["error"]
        # 8: actual tool execution
        events = http.get(f"{V1}/incidents/{inc['id']}/events", params={"limit": 500}).json()["items"]
        completed_tools = {e["tool_name"] for e in events if e["event_type"] == "tool_execution"
                           and e["status"] == "completed"}
        assert {"query_metrics", "search_traces"} <= completed_tools, completed_tools
        # 9: evidence
        evidence = http.get(f"{V1}/incidents/{inc['id']}/evidence").json()["items"]
        assert {"PROMETHEUS", "TEMPO"} <= {e["source_type"] for e in evidence}
        # 10-11: report + references
        content = http.get(f"{V1}/incidents/{inc['id']}/report").json()["content"]
        known = {e["evidence_id"] for e in evidence}
        assert content["root_cause"] and set(content["evidence_references"]) <= known
        assert content["root_cause"]["service"] == "payment-service"
    finally:
        # 12: stop scenario (always)
        http.post(f"{V1}/scenarios/payment-latency/stop")
        http.post(f"{V1}/scenarios/payment-latency/reset")
    # 13: recovery
    try:
        assert wait_until(lambda: 0 < prom_value(http) < 0.5, timeout=180, interval=5), "p95 did not recover"
    finally:
        stop.set()
        worker.join(timeout=30)
