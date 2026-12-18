"""Real Prometheus / Loki / Tempo ingestion and the agent's diagnostic tools run
against them. Requires `docker compose up -d` (skips otherwise)."""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from tests.conftest import LOKI, PROMETHEUS, SERVICES, TEMPO, checkout, require, wait_until

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))


@pytest.fixture(scope="module", autouse=True)
def stack_up() -> None:
    require(f"{PROMETHEUS}/-/ready", "Prometheus")
    require(f"{LOKI}/ready", "Loki")
    require(f"{TEMPO}/ready", "Tempo")
    for name, url in SERVICES.items():
        require(f"{url}/health", name)


@pytest.fixture(scope="module")
def traffic(http: httpx.Client) -> datetime:
    started = datetime.now(UTC)
    for _ in range(20):
        checkout(http)
    return started


def test_prometheus_scrapes_all_services(http: httpx.Client) -> None:
    targets = http.get(f"{PROMETHEUS}/api/v1/targets").json()["data"]["activeTargets"]
    up = {t["labels"]["job"]: t["health"] for t in targets}
    for service in SERVICES:
        assert up.get(service) == "up", up


def test_prometheus_query_and_time_filtering(http: httpx.Client, traffic: datetime) -> None:
    def rate() -> float:
        res = http.get(f"{PROMETHEUS}/api/v1/query", params={
            "query": 'sum(increase(http_server_requests_total{service="order-service",route="/orders"}[5m]))'}
        ).json()["data"]["result"]
        return float(res[0]["value"][1]) if res else 0.0

    assert wait_until(lambda: rate() > 0, timeout=30), "no order-service requests in Prometheus"
    old = http.get(f"{PROMETHEUS}/api/v1/query", params={
        "query": 'http_server_requests_total{service="order-service"}',
        "time": (datetime.now(UTC) - timedelta(days=30)).timestamp()}).json()["data"]["result"]
    assert old == []


def test_loki_receives_searchable_service_logs(http: httpx.Client, traffic: datetime) -> None:
    def search(service: str, event: str) -> list:
        resp = http.get(f"{LOKI}/loki/api/v1/query_range", params={
            "query": f'{{service_name="{service}"}} | event="{event}"', "limit": 5,
            "start": int((traffic - timedelta(minutes=1)).timestamp() * 1e9),
            "end": int(datetime.now(UTC).timestamp() * 1e9)})
        resp.raise_for_status()
        return resp.json()["data"]["result"]

    assert wait_until(lambda: search("payment-service", "payment_authorized"), timeout=60), "logs not in Loki"
    assert search("user-service", "payment_authorized") == []  # service filtering


def test_tempo_returns_linked_checkout_traces(http: httpx.Client, traffic: datetime) -> None:
    from app.diagnostics import analysis

    def find() -> list:
        return http.get(f"{TEMPO}/api/search", params={
            "q": '{ resource.service.name = "order-service" && kind = server }', "limit": 5,
            "start": int(traffic.timestamp()) - 60, "end": int(time.time()) + 1}).json().get("traces") or []

    traces = wait_until(find, timeout=60)
    assert traces, "no traces in Tempo"
    payload = http.get(f"{TEMPO}/api/v2/traces/{traces[0]['traceID']}").json()
    spans = analysis.parse_otlp_trace(payload)
    services = {s.service for s in spans}
    assert {"order-service", "user-service", "payment-service"} <= services, services
    result = analysis.analyze_trace(spans)
    assert result["span_count"] >= 5 and result["exclusive_ms_by_service"]


def test_each_diagnostic_tool_against_the_real_stack(traffic: datetime) -> None:
    from app.core.config import get_settings
    from app.database.session import Database
    from app.diagnostics.registry import ToolContext
    from app.diagnostics.tools import build_registry
    from app.schemas.agent import PlannedToolCall

    async def main() -> dict[str, str]:
        settings = get_settings()
        db = Database(settings)
        reg = build_registry(20)
        calls = {
            "inspect_service_dependencies": {"service": "order-service"},
            "query_metrics": {"service": "order-service", "metrics": ["latency_p95", "request_rate"]},
            "search_logs": {"service": "payment-service", "patterns": ["slow_operation"]},
            "search_traces": {"service": "order-service", "mode": "slow", "min_duration_ms": 50},
            "get_deployment_history": {"lookback_minutes": 1440},
            "check_service_health": {},
            "correlate_evidence": {},
        }
        results = {}
        async with httpx.AsyncClient() as http:
            ctx = ToolContext(settings, http, db.readonly_sessions, traffic - timedelta(minutes=5),
                              datetime.now(UTC), "order-service")
            for name, args in calls.items():
                validated = reg.validate(PlannedToolCall(tool_name=name, arguments=args))
                assert not isinstance(validated, str), validated
                outcome = await reg.execute(validated, ctx)
                results[name] = outcome.status if outcome.status == "completed" else f"failed: {outcome.error}"
        await db.dispose()
        return results

    results = asyncio.run(main())
    assert all(v == "completed" for v in results.values()), results
