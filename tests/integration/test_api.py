"""OpsLens backend API against a running backend + PostgreSQL + services."""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from tests.conftest import API, SERVICES, TOKEN, reachable, require, wait_until

V1 = f"{API}/api/v1"


@pytest.fixture(scope="module", autouse=True)
def backend_up() -> None:
    require(f"{V1}/health", "OpsLens backend")


def new_incident(http: httpx.Client, **overrides: Any) -> dict[str, Any]:
    body = {"title": "API test incident", "description": "Checkout API p95 latency increased.",
            "affected_service": "order-service", "severity": "high", **overrides}
    resp = http.post(f"{V1}/incidents", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_health_and_dependency_report(http: httpx.Client) -> None:
    assert http.get(f"{V1}/health").json()["status"] == "ok"
    deps = http.get(f"{V1}/health/dependencies").json()["dependencies"]
    assert {"postgres", "redis", "prometheus", "loki", "tempo", "otel_collector", "ollama"} <= set(deps)
    assert deps["postgres"]["status"] == "ok"
    assert "password" not in str(deps).lower()


def test_incident_crud_validation_and_pagination(http: httpx.Client) -> None:
    a, b = new_incident(http), new_incident(http, severity="low")
    assert a["status"] == "open" and a["end_time"] is None
    page = http.get(f"{V1}/incidents", params={"limit": 1}).json()
    assert len(page["items"]) == 1 and page["total"] >= 2 and page["items"][0]["id"] == b["id"]
    bad = http.post(f"{V1}/incidents", json={"title": "x", "description": "y", "affected_service": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"
    missing = http.get(f"{V1}/incidents/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    assert http.get(f"{V1}/incidents/not-a-uuid").status_code == 422


def test_services_and_dependency_graph(http: httpx.Client) -> None:
    items = http.get(f"{V1}/services").json()["items"]
    assert {s["id"] for s in items} == set(SERVICES)
    graph = http.get(f"{V1}/services/dependencies").json()
    assert {"source": "order-service", "target": "payment-service", "protocol": "http",
            "operation": "POST /payments", "sync": True} in graph["edges"]
    assert http.get(f"{V1}/services/unknown").status_code == 404


def test_deterministic_investigation_persists_events_evidence_and_report(http: httpx.Client) -> None:
    inc = new_incident(http)
    started = http.post(f"{V1}/incidents/{inc['id']}/investigate", json={"mode": "deterministic_demo"})
    assert started.status_code == 202 and started.json()["mode"] == "deterministic_demo"
    dup = http.post(f"{V1}/incidents/{inc['id']}/investigate", json={"mode": "deterministic_demo"})
    assert dup.status_code in (409, 202)  # 202 only if the first already finished (very fast stack)
    if dup.status_code == 409:
        assert dup.json()["error"]["code"] == "investigation_in_progress"
    done = wait_until(lambda: http.get(f"{V1}/incidents/{inc['id']}/investigation").json()["investigation"]
                      ["status"] in ("completed", "failed"), timeout=120, interval=1)
    assert done
    detail = http.get(f"{V1}/incidents/{inc['id']}/investigation").json()
    inv = detail["investigation"]
    assert inv["status"] == "completed", inv["error"]
    assert 1 <= inv["rounds_completed"] <= detail["limits"]["max_rounds"]
    assert inv["tool_calls_used"] <= detail["limits"]["max_tool_calls"]
    events = http.get(f"{V1}/incidents/{inc['id']}/events", params={"limit": 500}).json()["items"]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    tool_events = [e for e in events if e["event_type"] == "tool_execution" and e["status"] != "running"]
    assert tool_events and all(e["tool_name"] for e in tool_events)
    evidence = http.get(f"{V1}/incidents/{inc['id']}/evidence").json()["items"]
    assert evidence and all(e["evidence_id"].startswith("ev_") for e in evidence)
    one = http.get(f"{V1}/evidence/{evidence[0]['evidence_id']}").json()
    assert one["source_reference"]
    report = http.get(f"{V1}/incidents/{inc['id']}/report").json()
    content = report["content"]
    assert content["agent_mode"] == "deterministic_demo" and content["narrative_source"] == "deterministic"
    known = {e["evidence_id"] for e in evidence}
    assert set(content["evidence_references"]) <= known and not content["rejected_references"]
    assert http.get(f"{V1}/incidents/{inc['id']}").json()["status"] == "completed"


def test_sse_stream_replays_persisted_events(http: httpx.Client) -> None:
    inc = new_incident(http)
    http.post(f"{V1}/incidents/{inc['id']}/investigate", json={"mode": "deterministic_demo"})
    seen: list[str] = []
    with httpx.stream("GET", f"{V1}/incidents/{inc['id']}/events/stream", timeout=120) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("event: "):
                seen.append(line[7:])
                if line == "event: end":
                    break
    assert "investigation_event" in seen and "investigation_state" in seen and seen[-1] == "end"


@pytest.mark.skipif(reachable("http://127.0.0.1:11434/api/version"), reason="Ollama is running here")
def test_live_mode_without_ollama_is_a_clear_error_not_a_silent_fallback(http: httpx.Client) -> None:
    inc = new_incident(http)
    resp = http.post(f"{V1}/incidents/{inc['id']}/investigate", json={"mode": "live"})
    assert resp.status_code == 503 and resp.json()["error"]["code"] in ("llm_unavailable", "llm_model_missing")
    assert http.get(f"{V1}/incidents/{inc['id']}/investigation").status_code == 404
    status = http.get(f"{V1}/llm/status").json()
    assert status["reachable"] is False and status["configured_model"]


def test_metrics_endpoints_report_unavailable_prometheus_honestly(http: httpx.Client) -> None:
    resp = http.get(f"{V1}/metrics/summary")
    if reachable("http://127.0.0.1:9090/-/ready"):
        assert resp.status_code == 200
    else:
        assert resp.status_code == 503 and resp.json()["error"]["code"] == "prometheus_unavailable"


# ------------------------------------------------------------------ scenarios through the backend
@pytest.fixture
def scenarios_enabled(http: httpx.Client) -> Any:
    if not http.get(f"{V1}/scenarios").json()["fault_injection_enabled"]:
        pytest.skip("backend fault injection disabled")
    if len(TOKEN) < 8:
        pytest.skip("FAULT_ADMIN_TOKEN not set")
    yield
    http.post(f"{V1}/scenarios/payment-latency/reset")


def test_scenario_catalogue(http: httpx.Client) -> None:
    items = http.get(f"{V1}/scenarios").json()["items"]
    assert [s["id"] for s in items] == ["payment-latency", "db-pool-exhaustion", "memory-pressure",
                                        "queue-backlog", "deployment-regression"]
    for s in items:
        assert s["expected_observations"] and s["test_procedure"] and s["faults"]
        assert "expected_diagnosis" not in str(s).lower()  # ground truth lives only in test fixtures


def test_scenario_start_stop_reset_drive_real_service_faults(http: httpx.Client, scenarios_enabled: Any) -> None:
    started = http.post(f"{V1}/scenarios/payment-latency/start", json={"duration_seconds": 60})
    assert started.status_code == 201, started.text
    status = http.get(f"{V1}/scenarios/payment-latency/status").json()
    assert "provider_latency" in status["active_faults"]["payment-service"]
    assert http.post(f"{V1}/scenarios/payment-latency/start").status_code == 409
    stopped = http.post(f"{V1}/scenarios/payment-latency/stop").json()
    assert stopped["status"] == "stopped"
    assert not http.get(f"{V1}/scenarios/payment-latency/status").json()["active_faults"]["payment-service"]
    assert http.post(f"{V1}/scenarios/payment-latency/stop").status_code == 409
    reset = http.post(f"{V1}/scenarios/payment-latency/reset").json()
    assert set(reset["cleared"]) == set(SERVICES)


def test_deployment_scenario_records_deployment_and_rolls_back(http: httpx.Client, scenarios_enabled: Any) -> None:
    run = http.post(f"{V1}/scenarios/deployment-regression/start", json={"duration_seconds": 60}).json()
    try:
        assert run["observations"]["deployment_event_ids"]
        assert http.get(f"{SERVICES['payment-service']}/health").json()["version"] == "2.5.0"
    finally:
        http.post(f"{V1}/scenarios/deployment-regression/stop")
    assert http.get(f"{SERVICES['payment-service']}/health").json()["version"] == "2.4.1"
    time.sleep(0.2)
